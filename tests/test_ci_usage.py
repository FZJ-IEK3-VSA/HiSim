"""Tests for the CI resource monitoring: what it measures, what it flags and what it refuses to.

Two pieces are under test. The probe (``scripts/ci_resource_probe.py``) runs inside every CI job
and turns cgroup counters into a record; the collector (``scripts/ci_usage_report.py``) sweeps the
GitHub API, joins the probe's records onto the jobs that produced them and decides which jobs have
regressed.

The probe is tested for real rather than against a fake, because a fake would only prove that the
arithmetic is right and the arithmetic was never the risk: the risk is that a counter is unreadable
or misread on some machine. So one test allocates a known amount of memory between a start and a
report call, frees it again before the report, and asks that the reported peak still cover what the cgroup held
while the memory was in use. Two tests against a fake cgroup only show that this check fails for a peak that never
moves and passes for one that does. The remaining tests cover the decisions,
where the failure modes are quieter -- a regression rule that fires on noise makes the report
useless, and one that never fires makes it pointless.

Each test states the failure mode it catches.
"""

from __future__ import annotations

import contextlib
import email.message
import importlib.util
import io
import json
import sys
import urllib.error
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, ContextManager, Dict, Iterator, List, Optional, Tuple

import pytest

# Fast and dependency-free, so they run in the base tier that every pull request waits for.
pytestmark = pytest.mark.base


def _load(module_name: str) -> ModuleType:
    """Import one of the scripts by path.

    ``scripts/`` is not a package and is not importable by name from the test session, so the
    modules are loaded from their files. Cached in ``sys.modules`` under their own names so the
    dataclass-free module state is shared with anything else that loads them.
    """
    if module_name in sys.modules:
        return sys.modules[module_name]
    path = Path(__file__).resolve().parent.parent / "scripts" / f"{module_name}.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


probe = _load("ci_resource_probe")
collector = _load("ci_usage_report")


class TestProbeMeasures:
    """The probe has to produce numbers that move with what the job actually did."""

    # Large enough that neither the interpreter's own footprint nor a sampler's timing can
    # explain it away, small enough to allocate anywhere the tests run.
    ALLOCATION_BYTES = 256 * 1024 ** 2
    # How far the reported peak may sit below a memory.current reading taken earlier. The kernel
    # raises the high-water mark on every charge but without a lock, so two CPUs charging at once
    # can leave it a few charges (at most 2 MiB each, one huge page) below the usage they reached.
    WATERMARK_RACE_ALLOWANCE_BYTES = 16 * 1024 ** 2
    # What a fake cgroup's memory.current reads before its fake allocation.
    FAKE_BASELINE_BYTES = 1024 ** 3

    @classmethod
    def assert_peak_covers_held_memory(cls, record: Dict[str, Any], held_bytes: Optional[int]) -> None:
        """Assert that the probe's reported peak is at least what the cgroup held during the allocation.

        ``held_bytes`` is the cgroup's ``memory.current`` read while the test's allocation was in use,
        so it contains the allocation plus whatever every other process of the cgroup held at that
        moment. ``memory.peak`` is the kernel's high-water mark of ``memory.current``; it never falls
        below any earlier reading, whatever the other processes do afterwards. So a correct probe
        passes this check deterministically, also beside pytest-xdist workers that share the cgroup.
        A probe whose peak did not move for the allocation, or that reports the memory in use at the
        end instead of a peak, reports less than ``held_bytes`` and fails.

        Args:
            record: The probe's report, in which ``peak_memory_bytes`` is in bytes.
            held_bytes: The cgroup's ``memory.current`` in bytes while the allocation was held, or
                None if it could not be read.

        Raises:
            AssertionError: If the peak did not come from the cgroup's ``memory.peak``, or lies more
                than :attr:`WATERMARK_RACE_ALLOWANCE_BYTES` below ``held_bytes``.
        """
        assert record["peak_memory_method"] == probe.MeasurementMethod.CGROUP_PEAK.value, (
            f"the peak came from {record['peak_memory_method']}, not from the cgroup's memory.peak; "
            f"warnings: {record['warnings']}"
        )
        assert held_bytes is not None, "memory.current was unreadable while the allocation was held"
        shortfall = held_bytes - record["peak_memory_bytes"]
        assert shortfall <= cls.WATERMARK_RACE_ALLOWANCE_BYTES, (
            f"the reported peak of {record['peak_memory_bytes']} bytes is {shortfall} bytes below the "
            f"{held_bytes} bytes the cgroup held while {cls.ALLOCATION_BYTES} bytes were allocated"
        )

    @staticmethod
    def measure_across(state_dir: Path, hold: Callable[[], ContextManager[None]]) -> Tuple[Optional[int], Dict[str, Any]]:
        """Run the probe's start and report around one allocation and read the cgroup while it is held.

        The order is start, allocate, read ``memory.current``, free, report. The memory is freed
        before the report, so the report sees it only if the probe reads a high-water mark rather
        than the memory in use at the end.

        Args:
            state_dir: The probe's state directory.
            hold: A context manager factory that allocates on entry and frees on exit.

        Returns:
            ``(held_bytes, record)``: the cgroup's ``memory.current`` in bytes read while the memory
            was held (None if unreadable), and the probe's report.
        """
        instrument = probe.ResourceProbe(state_dir)
        instrument.start()
        with hold():
            held_bytes = probe.CgroupV2Reader().current_memory_bytes()
        return held_bytes, instrument.report(scope="unit-test")

    @contextlib.contextmanager
    def real_allocation(self) -> Iterator[None]:
        """Hold :attr:`ALLOCATION_BYTES` of touched memory of this process until the block exits.

        Every page is written once, so the kernel charges it to the cgroup; an allocation that is
        never touched is not charged.
        """
        ballast = bytearray(self.ALLOCATION_BYTES)
        ballast[::4096] = b"\x01" * len(ballast[::4096])
        yield
        del ballast

    @staticmethod
    def fake_cgroup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, current_bytes: int) -> Path:
        """Point the probe at a cgroup directory of plain files and return that directory.

        The directory holds ``memory.current`` and ``memory.peak`` (both ``current_bytes``) and a
        ``cpu.stat``; ``/proc/self/cgroup`` is replaced by a file naming the root, as in a container.
        ``reset_peak`` is replaced by one that refuses, because writing to a plain file would empty it
        instead of resetting it.
        """
        cgroup_dir = tmp_path / "cgroup"
        cgroup_dir.mkdir()
        (cgroup_dir / "memory.current").write_text(str(current_bytes), encoding="utf-8")
        (cgroup_dir / "memory.peak").write_text(str(current_bytes), encoding="utf-8")
        (cgroup_dir / "cpu.stat").write_text("usage_usec 0\n", encoding="utf-8")
        membership = tmp_path / "self-cgroup"
        membership.write_text("0::/\n", encoding="utf-8")
        monkeypatch.setattr(probe.CgroupV2Reader, "SYSFS_ROOT", cgroup_dir)
        monkeypatch.setattr(probe.CgroupV2Reader, "PROC_SELF_CGROUP", membership)
        monkeypatch.setattr(probe.CgroupV2Reader, "reset_peak", lambda reader: False)
        return cgroup_dir

    def fake_allocation(self, cgroup_dir: Path, *, peak_moves: bool) -> Callable[[], ContextManager[None]]:
        """Return a context manager factory that allocates :attr:`ALLOCATION_BYTES` in a fake cgroup.

        On entry ``memory.current`` rises by the allocation and, if ``peak_moves``, so does
        ``memory.peak``; on exit ``memory.current`` falls back. With ``peak_moves`` False the fake
        kernel is a counter whose peak does not move for a real allocation.
        """
        @contextlib.contextmanager
        def hold() -> Iterator[None]:
            held = str(self.FAKE_BASELINE_BYTES + self.ALLOCATION_BYTES)
            (cgroup_dir / "memory.current").write_text(held, encoding="utf-8")
            if peak_moves:
                (cgroup_dir / "memory.peak").write_text(held, encoding="utf-8")
            yield
            (cgroup_dir / "memory.current").write_text(str(self.FAKE_BASELINE_BYTES), encoding="utf-8")

        return hold

    def test_peak_memory_follows_a_real_allocation(self, tmp_path: Path) -> None:
        """Catches a probe that reports a peak unrelated to the memory the job used.

        The whole point of the monitoring is that a job growing from 8 GB to 14 GB shows up. A
        probe whose peak does not move when 256 MB is allocated would report a flat line
        forever and nobody would notice until a job was killed. The check compares the peak with
        what the cgroup held during the allocation, not with the memory in use at the start: the
        cgroup is shared by every pytest-xdist worker, and a neighbour that frees memory during the
        allocation lowers the rise above the start without lowering the peak below what was held.
        """
        held_bytes, record = self.measure_across(tmp_path, self.real_allocation)
        self.assert_peak_covers_held_memory(record, held_bytes)

    def test_a_peak_that_never_moves_fails_the_check(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Catches a check that no longer notices a probe whose peak stays where it was.

        The fake cgroup's ``memory.current`` rises by 256 MB during the allocation and its
        ``memory.peak`` stays at the baseline, so the probe reports a peak below what was held.
        """
        cgroup_dir = self.fake_cgroup(tmp_path, monkeypatch, self.FAKE_BASELINE_BYTES)
        held_bytes, record = self.measure_across(tmp_path / "state", self.fake_allocation(cgroup_dir, peak_moves=False))
        with pytest.raises(AssertionError, match="below the"):
            self.assert_peak_covers_held_memory(record, held_bytes)

    def test_a_peak_that_moves_passes_the_check(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Catches a check that fails every probe, so that the test above would prove nothing.

        The same fake cgroup, but its ``memory.peak`` rises with the allocation, as the kernel's does.
        """
        cgroup_dir = self.fake_cgroup(tmp_path, monkeypatch, self.FAKE_BASELINE_BYTES)
        held_bytes, record = self.measure_across(tmp_path / "state", self.fake_allocation(cgroup_dir, peak_moves=True))
        self.assert_peak_covers_held_memory(record, held_bytes)
        assert record["peak_memory_bytes"] == self.FAKE_BASELINE_BYTES + self.ALLOCATION_BYTES

    def test_peak_reset_never_claims_a_reset_across_processes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Catches a probe that reports a reset it cannot have made across steps.

        A write of nothing never reaches the kernel's reset handler, and since Linux 6.12 a
        real write only resets the descriptor that wrote it, so a separate report process
        cannot see a reset made by start. On a plain writable fake cgroup the old reset
        truncated the file and returned True; the record must instead say honestly that the
        peak was not reset and carry the warning for readers.
        """
        cgroup_dir = tmp_path / "cgroup"
        cgroup_dir.mkdir()
        (cgroup_dir / "memory.current").write_text(str(self.FAKE_BASELINE_BYTES), encoding="utf-8")
        (cgroup_dir / "memory.peak").write_text(str(self.FAKE_BASELINE_BYTES), encoding="utf-8")
        (cgroup_dir / "cpu.stat").write_text("usage_usec 0\n", encoding="utf-8")
        membership = tmp_path / "self-cgroup"
        membership.write_text("0::/\n", encoding="utf-8")
        monkeypatch.setattr(probe.CgroupV2Reader, "SYSFS_ROOT", cgroup_dir)
        monkeypatch.setattr(probe.CgroupV2Reader, "PROC_SELF_CGROUP", membership)

        reader = probe.CgroupV2Reader()
        assert reader.path == cgroup_dir
        assert reader.reset_peak() is False
        assert (cgroup_dir / "memory.peak").read_text(encoding="utf-8") == str(self.FAKE_BASELINE_BYTES)

        instrument = probe.ResourceProbe(tmp_path / "state")
        state = instrument.start()
        record = instrument.report(scope="unit-test")

        assert state["peak_was_reset"] is False
        assert record["peak_was_reset"] is False
        assert any("could not be reset" in warning for warning in record["warnings"])
        assert record["peak_memory_bytes"] == self.FAKE_BASELINE_BYTES

    def test_report_records_cpu_time_and_its_source(self, tmp_path: Path) -> None:
        """Catches a probe that silently reports a sampled number as an exact one.

        Durations from two different measurement methods are not comparable, so every record
        says which method produced it. A record that lost that label would let the collector
        build a trend line out of incomparable numbers.
        """
        instrument = probe.ResourceProbe(tmp_path)
        instrument.start()
        sum(index * index for index in range(200000))
        record = instrument.report(scope="unit-test")

        assert record["cpu_seconds"] is not None and record["cpu_seconds"] >= 0
        assert record["cpu_method"] in {method.value for method in probe.MeasurementMethod}
        assert record["peak_memory_method"] in {method.value for method in probe.MeasurementMethod}
        assert record["wall_seconds"] >= 0

    def test_a_record_holds_the_free_space_of_the_disks_it_can_read(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Catches a record without the disks, from which nobody can see that a server is filling up."""
        monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
        instrument = probe.ResourceProbe(tmp_path)
        instrument.start()
        record = instrument.report(scope="unit-test")

        assert [disk["path"] for disk in record["disks"]] == ["/", str(tmp_path)]
        assert all(0 <= disk["free_bytes"] <= disk["total_bytes"] for disk in record["disks"])
        assert f"| free disk, `{tmp_path}` |" in probe.ResourceProbe.render_summary(record)

    def test_a_disk_that_cannot_be_read_is_named_and_left_out(self, tmp_path: Path) -> None:
        """Catches a missing workspace that costs the job its whole record."""
        warnings: List[str] = []
        disks = probe.DiskSpace.measure([str(tmp_path / "missing"), str(tmp_path)], warnings)
        assert [disk["path"] for disk in disks] == [str(tmp_path)]
        assert len(warnings) == 1 and "missing" in warnings[0]

    def test_a_broken_probe_never_fails_the_job(self, tmp_path: Path) -> None:
        """Catches the worst possible regression: monitoring that can turn a green job red.

        The probe runs in every job of every workflow. Reporting without a start call is the
        easiest way to break it, and it must still exit 0.
        """
        exit_code = probe.main(["report", "--state-dir", str(tmp_path / "never-written"),
                                "--out", str(tmp_path / "out.json")])
        assert exit_code == 0

    def test_summary_survives_a_record_with_nothing_in_it(self) -> None:
        """Catches a summary renderer that crashes on the gaps it is meant to describe."""
        rendered = probe.ResourceProbe.render_summary({"warnings": ["nothing was readable"]})
        assert "n/a" in rendered
        assert "nothing was readable" in rendered


class TestRegressionRules:
    """The rules decide what lands in the report, so they are tested from both sides."""

    WORKFLOW = "tests"
    JOB = "pytest (base)"
    BASELINE_SECONDS = 240.0
    GIB = 1024 ** 3

    def _statistics(self, baseline: List[float], recent: List[float],
                    conclusion: str = "success") -> Any:
        """Build a JobStatistics from two lists of durations in seconds."""
        stats = collector.JobStatistics(self.WORKFLOW, self.JOB)
        stats.baseline = [{"wall_seconds": value, "conclusion": conclusion} for value in baseline]
        stats.recent = [{"wall_seconds": value, "conclusion": conclusion} for value in recent]
        return stats

    def test_a_job_that_doubled_is_reported(self) -> None:
        """Catches rules so lax that the regression the whole report exists for slips through."""
        stats = self._statistics([240.0] * 6, [500.0] * 4)
        finding = collector.RegressionRules.duration_regression(stats)

        assert finding is not None
        assert finding["job_name"] == self.JOB
        assert finding["factor"] == pytest.approx(500.0 / 240.0)

    def test_ordinary_noise_is_not_reported(self) -> None:
        """Catches rules so tight that every busy afternoon fills the report with false alarms.

        Shared runners vary by tens of percent between runs for reasons nobody controls. A
        report that flags that is a report people stop opening, and then the real regression
        goes unread too.
        """
        stats = self._statistics([240.0, 260.0, 230.0, 250.0, 245.0, 255.0],
                                 [265.0, 250.0, 270.0])
        assert collector.RegressionRules.duration_regression(stats) is None

    def test_a_large_relative_jump_on_a_fast_job_is_not_reported(self) -> None:
        """Catches a rule that reports proportion without magnitude.

        A four-second job becoming a nine-second one has more than doubled and is worth
        nobody's morning; the absolute threshold is what keeps such jobs out.
        """
        stats = self._statistics([4.0] * 6, [9.0] * 4)
        assert collector.RegressionRules.duration_regression(stats) is None

    def test_too_few_runs_are_not_reported(self) -> None:
        """Catches a rule that calls a regression from one or two runs.

        A branch pushed twice yesterday is not evidence of anything, and a report that treats
        it as evidence is wrong more often than it is right.
        """
        stats = self._statistics([240.0] * 6, [600.0])
        assert collector.RegressionRules.duration_regression(stats) is None

    def test_cancelled_runs_do_not_move_the_baseline(self) -> None:
        """Catches a baseline poisoned by jobs that stopped early for unrelated reasons.

        Cancellation is routine here: pushing again cancels the previous run mid-flight. Those
        short durations say nothing about cost, and counting them would make a busy day look
        like an improvement and the next quiet day look like a regression.
        """
        stats = self._statistics([240.0] * 6, [500.0] * 4)
        stats.baseline += [{"wall_seconds": 3.0, "conclusion": "cancelled"} for _ in range(20)]

        assert stats.baseline_duration() == pytest.approx(self.BASELINE_SECONDS)

    def test_memory_growth_is_reported_in_its_own_right(self) -> None:
        """Catches a report that only watches the clock.

        A job can hold its duration exactly while its memory climbs towards the runner's
        ceiling, and the first symptom of crossing it is a job killed without a usable message.
        """
        stats = collector.JobStatistics(self.WORKFLOW, self.JOB)
        stats.baseline = [{"peak_memory_bytes": 4 * self.GIB, "conclusion": "success"}] * 6
        stats.recent = [{"peak_memory_bytes": 9 * self.GIB, "conclusion": "success"}] * 4

        finding = collector.RegressionRules.memory_regression(stats)
        assert finding is not None
        assert finding["factor"] == pytest.approx(2.25)

    def test_a_finding_names_the_branches_it_came_from(self) -> None:
        """Catches a report that cannot distinguish a landed regression from a WIP branch.

        Medians are taken across every branch, so a job flagged as slower may have regressed on
        main or may just be one person pushing a slow branch repeatedly. Without the branch
        names the reader has to open the runs to find out which.
        """
        stats = self._statistics([240.0] * 6, [500.0] * 4)
        for index, record in enumerate(stats.recent):
            record["branch"] = "feature-x" if index else "main"

        finding = collector.RegressionRules.duration_regression(stats)
        assert finding is not None
        assert finding["branches"][0] == "feature-x"
        assert "main" in finding["branches"]


class TestArtifactJoining:
    """A measurement joined onto the wrong job is worse than a measurement that was dropped."""

    RUN_ID = 99

    def _records(self) -> List[Dict[str, Any]]:
        """Return two sibling matrix jobs of one run, as the API describes them."""
        return [
            {"run_id": self.RUN_ID, "job_id": 1, "job_name": "pytest (base)", "runner_name": "runner-a"},
            {"run_id": self.RUN_ID, "job_id": 2, "job_name": "pytest (local-lpg)", "runner_name": "runner-b"},
        ]

    def test_the_runner_identifies_the_job(self) -> None:
        """Catches a join that ignores the one identifier both sides actually share."""
        metrics = {"runner_name": "runner-b", "job": "pytest", "scope": "local-lpg"}
        matched = collector.ResourceArtifactJoiner.match(metrics, self._records())
        assert matched is not None and matched["job_id"] == 2

    def test_the_name_identifies_the_job_when_the_runner_does_not(self) -> None:
        """Catches a join that gives up whenever the runner name is missing or reused.

        The API reports a rendered display name, ``pytest (base)``, while the probe knows only
        the job's YAML id and its scope. Matching on word content is what bridges the two.
        """
        metrics = {"runner_name": None, "job": "pytest", "scope": "base"}
        matched = collector.ResourceArtifactJoiner.match(metrics, self._records())
        assert matched is not None and matched["job_id"] == 1

    def test_an_ambiguous_measurement_is_dropped_rather_than_guessed(self) -> None:
        """Catches a join that attributes a measurement to whichever job it happened to see first.

        A wrongly attributed peak invents a memory regression in a job that never grew, and the
        person who investigates it finds nothing. Dropping it is counted and reported instead.
        """
        metrics = {"runner_name": "runner-c", "job": "pytest", "scope": ""}
        assert collector.ResourceArtifactJoiner.match(metrics, self._records()) is None


class TestIndexBookkeeping:
    """The index is what keeps a nightly sweep affordable, so its arithmetic has to hold."""

    WINDOW_DAYS = 30

    @staticmethod
    def _record(created: datetime, run_id: int = 1, **extra: Any) -> Dict[str, Any]:
        """Return a minimal indexable record created at ``created``."""
        record = {
            "run_id": run_id,
            "job_id": run_id * 10,
            "created_at": collector.Timestamps.format(created),
            "workflow": "tests",
            "job_name": "pytest (base)",
            "conclusion": "success",
            "wall_seconds": 100.0,
        }
        record.update(extra)
        return record

    def test_records_outside_the_window_are_pruned(self, tmp_path: Path) -> None:
        """Catches an index that grows without bound until the nightly job runs out of memory."""
        now = collector.Timestamps.now()
        index = collector.UsageIndex()
        index.add(self._record(now, run_id=1))
        index.add(self._record(now - timedelta(days=90), run_id=2))

        index.save(str(tmp_path / "index.json"), now - timedelta(days=self.WINDOW_DAYS))
        reloaded = collector.UsageIndex.load(str(tmp_path / "index.json"))
        assert [record["run_id"] for record in reloaded.values()] == [1]

    def test_the_sweep_starts_before_the_watermark(self) -> None:
        """Catches a sweep that skips runs which were still in flight when it last ran.

        A run created before the watermark but finished after it would never be recorded at
        all, and the longest runs -- the ones most worth tracking -- are exactly the ones in
        flight when a nightly job starts.
        """
        now = collector.Timestamps.now()
        index = collector.UsageIndex()
        index.add(self._record(now - timedelta(hours=1)))

        sweep_start = index.sweep_start(now - timedelta(days=self.WINDOW_DAYS))
        assert sweep_start < now - timedelta(hours=1)

    def test_a_cold_start_sweeps_the_whole_window(self) -> None:
        """Catches a first run, or one after the index expired, that silently reports nothing."""
        window_start = collector.Timestamps.now() - timedelta(days=self.WINDOW_DAYS)
        assert collector.UsageIndex().sweep_start(window_start) == window_start

    def test_a_corrupt_index_is_treated_as_no_index(self, tmp_path: Path) -> None:
        """Catches a nightly job that dies on a truncated artifact instead of starting over."""
        broken = tmp_path / "index.json"
        broken.write_text("{not json", encoding="utf-8")
        assert not list(collector.UsageIndex.load(str(broken)).values())

    def test_resource_data_survives_a_re_sweep(self) -> None:
        """Catches an overlap that discards measurements whose artifacts have since expired.

        The sweep re-reads the last few hours every night. If the fresh API record simply
        replaced the indexed one, every re-read would drop the memory figures joined onto it,
        and re-downloading them is the most expensive thing the collector can do.
        """
        now = collector.Timestamps.now()
        existing = self._record(now, peak_memory_bytes=5 * 1024 ** 3, cpu_seconds=42.0)
        fresh = self._record(now)
        collector.JobRecord.carry_resources(existing, fresh)

        assert fresh["peak_memory_bytes"] == 5 * 1024 ** 3
        assert fresh["cpu_seconds"] == 42.0

    def test_a_job_that_never_started_is_not_recorded_as_instant(self) -> None:
        """Catches skipped and queued jobs being folded in as zero-second successes.

        They would drag every median towards zero and invent a regression the next time the
        job actually ran.
        """
        run = {"id": 1, "name": "tests", "created_at": "2026-09-01T00:00:00Z"}
        skipped = {"id": 2, "name": "pytest (base)", "started_at": None, "completed_at": None}
        assert collector.JobRecord.from_api(run, skipped) is None


class TestGivingUpOnAMeasurement:
    """A record whose artifact never arrives has to stop being asked for.

    The sweep only reads artifacts newer than its watermark, so one that was missed -- a failed
    sweep, a download cap, a deleted artifact -- is missed for good. Without a deadline its
    record would sit in the wanted list of every sweep for the whole window, spending requests
    that cannot succeed and standing in the report as a measurement still to come.
    """

    GIB = 1024 ** 3

    @staticmethod
    def _record(created: datetime, run_id: int, branch: str = "main", **extra: Any) -> Dict[str, Any]:
        """Return a record of ``branch`` that carries no measurement."""
        record = {
            "run_id": run_id,
            "job_id": run_id * 10,
            "created_at": collector.Timestamps.format(created),
            "workflow": "tests",
            "job_name": "pytest (base)",
            "conclusion": "success",
            "wall_seconds": 100.0,
            "branch": branch,
        }
        record.update(extra)
        return record

    def test_a_record_that_waited_a_day_is_given_up_on(self) -> None:
        """Catches a wanted list that keeps asking for artifacts that will never be there.

        Every sweep would re-list the same runs, spend its download budget on them, find
        nothing, and have less of that budget left for the runs whose artifacts do still exist.
        """
        now = collector.Timestamps.now()
        index = collector.UsageIndex()
        index.add(self._record(now - timedelta(hours=25), run_id=1))
        index.add(self._record(now - timedelta(hours=2), run_id=2))

        marked = index.expire_stale_resource_records("main", now)

        assert marked == 1
        assert sorted(index.runs_missing_resources("main")) == [2], "the stale run is still wanted"
        stale = next(record for record in index.values() if record["run_id"] == 1)
        assert stale["peak_memory_method"] == collector.JobRecord.MEASUREMENT_EXPIRED
        assert "peak_memory_bytes" not in stale, "a missing measurement was invented as a number"

    def test_a_branch_nobody_collects_is_not_called_expired(self) -> None:
        """Catches a deadline applied to records that were never waiting for anything.

        Pull-request artifacts are deliberately not collected; the numbers are in the job's own
        summary. Marking them expired would report a failure of collection where there was a
        decision not to collect.
        """
        now = collector.Timestamps.now()
        index = collector.UsageIndex()
        index.add(self._record(now - timedelta(hours=48), run_id=3, branch="feature-x"))

        assert index.expire_stale_resource_records("main", now) == 0
        assert index.expired_count() == 0

    def test_a_late_artifact_still_wins_over_the_marker(self) -> None:
        """Catches a marker that outranks a real measurement.

        The join is by name matching, so an artifact for a record already given up on should
        not turn up -- but if one does, the number it carries is worth more than the note
        saying no number was expected.
        """
        now = collector.Timestamps.now()
        record = self._record(now - timedelta(hours=30), run_id=4)
        collector.JobRecord.mark_expired(record)

        collector.JobRecord.attach_resources(record, {
            "peak_memory_bytes": 3 * self.GIB, "peak_memory_method": "cgroup.memory.peak",
            "cpu_seconds": 12.0,
        })

        assert record["peak_memory_bytes"] == 3 * self.GIB
        assert record["peak_memory_method"] == "cgroup.memory.peak"
        assert not collector.JobRecord.is_expired(record)

    def test_the_marker_survives_a_re_sweep(self) -> None:
        """Catches an overlap that quietly puts a given-up record back into the wanted list.

        The sweep re-reads the last few hours and replaces each record with its fresh API twin.
        A twin that lost the marker would be wanted again, and would be given up on again the
        next hour, forever.
        """
        now = collector.Timestamps.now()
        existing = self._record(now - timedelta(hours=30), run_id=5)
        collector.JobRecord.mark_expired(existing)
        fresh = self._record(now - timedelta(hours=30), run_id=5)

        collector.JobRecord.carry_resources(existing, fresh)

        assert collector.JobRecord.is_expired(fresh)


def _metrics_zip(metrics: Dict[str, Any]) -> bytes:
    """Return the bytes of a resource-monitor artifact holding one ``metrics.json``."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("metrics.json", json.dumps(metrics))
    return buffer.getvalue()


class _FakeArtifactApi:
    """A GitHubApi stand-in that serves a fixed artifact listing out of memory.

    What the sweep does *not* download is what the Collection section reports, so the counting
    is exercised through the real sweep with a listing the test controls, rather than by
    setting the counters by hand.
    """

    def __init__(self, artifacts: List[Dict[str, Any]], payloads: Dict[int, bytes]) -> None:
        self.artifacts = artifacts
        self.payloads = payloads
        self.calls: List[Any] = []
        self.requests_made = 0

    def paginate(self, path: str, item_key: str, params: Optional[Dict[str, Any]] = None,
                 max_pages: int = 100) -> Iterator[Dict[str, Any]]:
        """Yield the whole fixed listing as one page."""
        self.calls.append((path, item_key, params, max_pages))
        self.requests_made += 1
        yield from self.artifacts

    def download_artifact(self, artifact_id: int) -> Optional[bytes]:
        """Return the zip prepared for ``artifact_id``, or None when there is none."""
        self.requests_made += 1
        return self.payloads.get(artifact_id)


class TestReportRendering:
    """The report is the entire user interface, so it has to render whatever the sweep produced."""

    def _index(self, records: List[Dict[str, Any]]) -> Any:
        """Return an index holding ``records``."""
        index = collector.UsageIndex()
        for record in records:
            index.add(record)
        return index

    def test_a_quiet_night_still_says_so(self) -> None:
        """Catches a report that renders an empty page when nothing regressed.

        Most mornings nothing has regressed, and a report that says nothing on those mornings
        is indistinguishable from a broken one.
        """
        now = collector.Timestamps.now()
        record = {
            "run_id": 1, "job_id": 1, "created_at": collector.Timestamps.format(now),
            "workflow": "tests", "job_name": "pytest (base)", "conclusion": "success",
            "wall_seconds": 120.0,
        }
        report = collector.UsageReport(self._index([record]), now - timedelta(days=30),
                                       now - timedelta(days=3), {"requests_made": 3})
        rendered = report.render()

        assert "No job's median duration grew" in rendered
        assert "runner-minutes" in rendered

    def test_a_partial_sweep_is_visible_in_the_report(self) -> None:
        """Catches a truncated sweep being mistaken for a quiet week.

        When the request budget runs out the report covers less than it claims to, and a reader
        comparing it against yesterday's needs to know that before concluding anything.
        """
        now = collector.Timestamps.now()
        report = collector.UsageReport(self._index([]), now - timedelta(days=30),
                                       now - timedelta(days=3),
                                       {"partial": True, "stopped_because": "budget used up",
                                        "requests_made": 500})
        assert "partial sweep" in report.render()

    def test_a_job_given_up_on_is_not_rendered_as_never_measured(self) -> None:
        """Catches a report that renders an abandoned measurement as an ordinary gap.

        ``n/a`` says nobody measures this job; ``expired`` says somebody meant to and the
        artifact never arrived. Reading the second as the first hides a collection that has
        stopped working, and reading it as a number would be worse still.
        """
        now = collector.Timestamps.now()
        record = {
            "run_id": 4, "job_id": 40, "created_at": collector.Timestamps.format(now - timedelta(hours=30)),
            "workflow": "tests", "job_name": "pytest (local-lpg)", "conclusion": "success",
            "wall_seconds": 900.0, "branch": "main",
        }
        index = self._index([record])
        index.expire_stale_resource_records("main", now)

        rendered = collector.UsageReport(index, now - timedelta(days=30), now - timedelta(days=3),
                                         {"requests_made": 4}).render()

        assert "| expired |" in rendered, "an abandoned record was rendered as n/a or as a number"

    def test_the_collection_section_says_how_far_behind_the_sweep_is(self) -> None:
        """Catches a backlog that only shows up as a report that is quietly thinner.

        Four golden workflows upload 88 records per push to main, and each sweep downloads at
        most a few hundred artifacts. Whether the sweep is draining that or falling behind it
        is invisible in the tables -- the jobs simply have no memory figures yet -- so the
        counts are the only place it can be read.
        """
        now = collector.Timestamps.now()
        stamp = collector.Timestamps.format(now)
        index = self._index([
            {"run_id": 1, "job_id": 10, "created_at": stamp, "workflow": "tests",
             "job_name": "pytest (base)", "conclusion": "success", "wall_seconds": 300.0,
             "branch": "main", "runner_name": "runner-a"},
            {"run_id": 2, "job_id": 20, "created_at": stamp, "workflow": "quality",
             "job_name": "mypy", "conclusion": "success", "wall_seconds": 120.0,
             "branch": "main", "runner_name": "runner-b"},
            {"run_id": 3, "job_id": 30,
             "created_at": collector.Timestamps.format(now - timedelta(hours=25)),
             "workflow": "tests", "job_name": "pytest (local-lpg)", "conclusion": "success",
             "wall_seconds": 800.0, "branch": "main", "runner_name": "runner-c"},
        ])
        api = _FakeArtifactApi(
            artifacts=[
                {"id": 11, "name": "ci-usage-tests-pytest-base-attempt1", "created_at": stamp,
                 "expired": False, "workflow_run": {"id": 1, "head_branch": "main"}},
                {"id": 12, "name": "ci-usage-quality-mypy-attempt1", "created_at": stamp,
                 "expired": False, "workflow_run": {"id": 2, "head_branch": "main"}},
                {"id": 13, "name": "ci-usage-tests-pytest-base-attempt1", "created_at": stamp,
                 "expired": False, "workflow_run": {"id": 9, "head_branch": "feature-x"}},
                {"id": 14, "name": "coverage-html", "created_at": stamp,
                 "expired": False, "workflow_run": {"id": 1, "head_branch": "main"}},
            ],
            payloads={11: _metrics_zip({"runner_name": "runner-a", "job": "pytest", "scope": "base",
                                        "peak_memory_bytes": 5 * 1024 ** 3,
                                        "peak_memory_method": "cgroup.memory.peak"})},
        )
        sweep = collector.UsageCollector(api, index)
        sweep.diagnostics["records_expired"] = index.expire_stale_resource_records("main", now)
        sweep.sweep_resources(now - timedelta(hours=8), [1, 2], 1, "main")
        sweep.diagnostics["requests_made"] = api.requests_made

        rendered = collector.UsageReport(index, now - timedelta(days=30),
                                         now - timedelta(days=3), sweep.diagnostics).render()

        assert "- resource artifacts downloaded: 1" in rendered
        assert "- resource artifacts still waiting on the memory branch: 1" in rendered
        assert "- artifacts skipped, their run is not on the memory branch: 1" in rendered
        assert "- records given up on after 24 h: 1 this sweep, 1 in the index" in rendered
        joined = next(record for record in index.values() if record["run_id"] == 1)
        assert joined["peak_memory_bytes"] == 5 * 1024 ** 3, "the one downloaded artifact was not joined"

    def test_the_last_cold_cache_run_is_reported_with_its_failed_jobs(self) -> None:
        """Catches a failing weekly cold-cache run that the report does not mention.

        The cold run is the only one that exercises the code a warm cache skips, so its outcome is
        reported on its own: the newest run of its workflow, with the jobs that failed by name. An
        older run's success must not hide the newer failure, and other workflows do not count.
        """
        now = collector.Timestamps.now()
        path = collector.UsageReport.COLD_CACHE_WORKFLOW_PATH

        def record(run_id: int, job_id: int, hours_ago: int, job_name: str, conclusion: str,
                   workflow_path: str = path) -> Dict[str, Any]:
            """One job record of run ``run_id``, created ``hours_ago`` hours before now."""
            return {"run_id": run_id, "job_id": job_id, "workflow": "weekly cold cache",
                    "workflow_path": workflow_path, "job_name": job_name, "conclusion": conclusion,
                    "created_at": collector.Timestamps.format(now - timedelta(hours=hours_ago)),
                    "wall_seconds": 60.0}

        index = self._index([
            record(1, 10, 200, "tests / pytest (base)", "success"),
            record(2, 20, 30, "tests / pytest (base)", "success"),
            record(2, 21, 30, "tests / pytest (local-lpg)", "failure"),
            record(2, 22, 30, "golden-year / golden-year python x", "failure"),
            record(3, 30, 1, "pytest (base)", "failure", workflow_path=".github/workflows/tests.yml"),
        ])

        rendered = collector.UsageReport(index, now - timedelta(days=30), now - timedelta(days=3),
                                         {"requests_made": 1}).render()

        assert "## Last weekly cold-cache run" in rendered
        assert "Run 2 of " in rendered and "**failure**, 2 of 3 jobs failed" in rendered
        assert "`golden-year / golden-year python x`, `tests / pytest (local-lpg)`." in rendered
        quiet = collector.UsageReport(self._index([]), now - timedelta(days=30), now - timedelta(days=3),
                                      {"requests_made": 1}).render()
        assert "No run of the weekly cold-cache workflow finished in the window." in quiet

    def test_the_cold_cache_run_counts_latest_attempts_and_timeouts(self) -> None:
        """Catches a cold-cache outcome read from the wrong jobs.

        A re-run gives the jobs it repeats new ids, so the index keeps the failed first attempt
        beside the passing second one: only the latest attempt of each job may count. A job that
        timed out failed, although its conclusion is not ``failure``. Skipped jobs (the called
        workflows' own merge jobs) did not run and are not counted.
        """
        now = collector.Timestamps.now()

        def record(job_id: int, attempt: int, job_name: str, conclusion: str) -> Dict[str, Any]:
            """One job record of the cold run 7, created two hours before now."""
            return {"run_id": 7, "job_id": job_id, "run_attempt": attempt, "workflow": "weekly cold cache",
                    "workflow_path": ".github/workflows/weekly-cold-cache.yml", "job_name": job_name,
                    "conclusion": conclusion,
                    "created_at": collector.Timestamps.format(now - timedelta(hours=2)),
                    "wall_seconds": 60.0}

        def rendered(records: List[Dict[str, Any]]) -> str:
            """The report over ``records``."""
            return str(collector.UsageReport(self._index(records), now - timedelta(days=30),
                                             now - timedelta(days=3), {"requests_made": 1}).render())

        rerun = [
            record(70, 1, "tests / pytest (local-lpg)", "failure"),
            record(80, 2, "tests / pytest (local-lpg)", "success"),
            record(71, 1, "tests / pytest (base)", "success"),
            record(72, 1, "tests / merge the inputs cache", "skipped"),
        ]
        assert "Run 7 of " in rendered(rerun) and "**success**, 0 of 2 jobs failed." in rendered(rerun)
        timed_out = rerun + [record(73, 1, "golden-year / golden-year python x", "timed_out")]
        assert "**failure**, 1 of 3 jobs failed: `golden-year / golden-year python x`." in rendered(timed_out)

    def test_the_last_assemblies_nightly_run_is_reported_beside_the_cold_run(self) -> None:
        """Catches a failing assembly nightly tier that the report does not mention.

        The nightly tier runs on a schedule only, so no pull request shows its failure; the report
        gives its last run a section of its own, read like the cold run's from its own workflow's
        records only, so a failed nightly job does not make the cold run fail and the other way round.
        """
        now = collector.Timestamps.now()
        nightly = collector.UsageReport.ASSEMBLIES_NIGHTLY_WORKFLOW_PATH
        index = self._index([
            {"run_id": 5, "job_id": 50, "workflow": "assemblies nightly", "workflow_path": nightly,
             "job_name": "assemblies nightly tier", "conclusion": "failure",
             "created_at": collector.Timestamps.format(now - timedelta(hours=3)), "wall_seconds": 1600.0},
        ])

        rendered = collector.UsageReport(index, now - timedelta(days=30), now - timedelta(days=3),
                                         {"requests_made": 1}).render()

        assert "## Last nightly assemblies run" in rendered
        assert "Run 5 of " in rendered
        assert "**failure**, 1 of 1 jobs failed: `assemblies nightly tier`." in rendered
        assert "No run of the weekly cold-cache workflow finished in the window." in rendered

    def test_the_index_round_trips_through_json(self, tmp_path: Path) -> None:
        """Catches an index that cannot be written and read back, which breaks every later night."""
        now = collector.Timestamps.now()
        index = self._index([{
            "run_id": 7, "job_id": 70, "created_at": collector.Timestamps.format(now),
            "workflow": "quality", "job_name": "mypy", "conclusion": "success",
            "wall_seconds": 61.0, "peak_memory_bytes": 2 * 1024 ** 3,
        }])
        path = tmp_path / "index.json"
        index.save(str(path), now - timedelta(days=30))

        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["schema"] == collector.UsageIndex.SCHEMA
        assert payload["watermark"] is not None
        reloaded = collector.UsageIndex.load(str(path))
        assert list(reloaded.values())[0]["peak_memory_bytes"] == 2 * 1024 ** 3


#: The collector's GitHub client as a base class. The collector module is loaded from its file at run time
#: (``_load``), so mypy cannot resolve its classes; the alias states that the base is only known then.
_GitHubApi: Any = collector.GitHubApi


class _ScriptedApi(_GitHubApi):
    """A GitHubApi whose network answers come from a script, one answer per attempt.

    Only the network call is replaced, so the retries, the backoff and the error handling under
    test are the real client's. An answer is either the response body or the exception the
    attempt raises; the waits between attempts are recorded instead of slept.
    """

    def __init__(self, answers: List[Any]) -> None:
        super().__init__("owner/repo", token=None, max_requests=100)
        self.answers = list(answers)
        self.urls: List[str] = []
        self.waits_seconds: List[float] = []
        self.sleep = self.waits_seconds.append

    def _fetch(self, request: Any, opener: Any) -> bytes:  # pylint: disable=unused-argument
        """Return or raise the next scripted answer."""
        self.urls.append(request.full_url)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return bytes(answer)

    @staticmethod
    def server_error() -> Exception:
        """Return the HTTP 500 the failed ci-usage runs died of."""
        return urllib.error.HTTPError("https://api.github.com/x", 500, "Internal Server Error", email.message.Message(), None)

    @staticmethod
    def body(document: Dict[str, Any]) -> bytes:
        """Return ``document`` as a JSON response body."""
        return json.dumps(document).encode("utf-8")

    @classmethod
    def run_listing(cls) -> bytes:
        """Return a run listing with one finished run, run 7."""
        created = collector.Timestamps.format(collector.Timestamps.now())
        return cls.body({"workflow_runs": [{"id": 7, "status": "completed", "created_at": created,
                                            "name": "tests", "path": ".github/workflows/tests.yml"}]})

    @classmethod
    def job_listing(cls) -> bytes:
        """Return the job listing of run 7, one job of two minutes."""
        return cls.body({"jobs": [{"id": 70, "name": "pytest (base)", "conclusion": "success",
                                   "started_at": "2026-10-14T10:00:00Z", "completed_at": "2026-10-14T10:02:00Z"}]})


class TestTransientApiErrors:
    """hisim-v511: one GitHub API error is retried with backoff, and a lasting one only skips a part."""

    def test_a_500_followed_by_a_200_is_retried_after_a_backoff(self) -> None:
        """Catches the client giving up, or retrying without waiting, on one HTTP 500."""
        api = _ScriptedApi([_ScriptedApi.server_error(), _ScriptedApi.body({"jobs": []})])

        assert api.get("actions/runs/7/jobs") == {"jobs": []}
        assert api.requests_made == 2
        assert len(api.waits_seconds) == 1
        assert collector.GitHubApi.BACKOFF_BASE_SECONDS / 2 <= api.waits_seconds[0] <= api.BACKOFF_BASE_SECONDS

    def test_the_waits_grow_until_the_last_attempt_fails(self) -> None:
        """Catches a retry loop without exponential backoff, or one that swallows the last failure."""
        api = _ScriptedApi([urllib.error.URLError("connection reset")] * collector.GitHubApi.MAX_ATTEMPTS)

        with pytest.raises(collector.ApiRequestFailed, match="connection reset"):
            api.get("actions/runs")
        assert len(api.waits_seconds) == collector.GitHubApi.MAX_ATTEMPTS - 1
        ceilings = [min(api.BACKOFF_CAP_SECONDS, api.BACKOFF_BASE_SECONDS * 2 ** n)
                    for n in range(len(api.waits_seconds))]
        assert all(ceiling / 2 <= wait <= ceiling for wait, ceiling in zip(api.waits_seconds, ceilings, strict=True))

    def test_a_retried_job_listing_is_recorded(self) -> None:
        """Catches a transient error on a job listing losing the run's jobs."""
        api = _ScriptedApi([_ScriptedApi.run_listing(), _ScriptedApi.server_error(), _ScriptedApi.job_listing()])
        sweep = collector.UsageCollector(api, collector.UsageIndex())

        sweep.sweep_runs(collector.Timestamps.now() - timedelta(hours=1))

        assert sweep.diagnostics["jobs_recorded"] == 1
        assert sweep.diagnostics["skipped"] == []
        assert not sweep.diagnostics["partial"]

    def test_a_job_listing_that_keeps_failing_is_skipped_and_named(self) -> None:
        """Catches one permanently failing page failing the whole sweep, as in the runs of 2026-10-13/14."""
        failures = [_ScriptedApi.server_error()] * collector.GitHubApi.MAX_ATTEMPTS
        api = _ScriptedApi([_ScriptedApi.run_listing()] + failures)
        sweep = collector.UsageCollector(api, collector.UsageIndex())

        sweep.sweep_runs(collector.Timestamps.now() - timedelta(hours=1))

        assert len(sweep.diagnostics["skipped"]) == 1
        assert sweep.diagnostics["skipped"][0].startswith("the jobs of run 7: failed 5 times")
        assert not sweep.diagnostics["partial"]

    def test_the_report_names_what_was_skipped_and_exits_0(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Catches a sweep with a failed run listing exiting non-zero or writing no overview."""
        api = _ScriptedApi([_ScriptedApi.server_error()] * collector.GitHubApi.MAX_ATTEMPTS)
        monkeypatch.setattr(collector, "GitHubApi", lambda repository, token, max_requests: api)
        monkeypatch.setenv("GH_TOKEN", "test-token")
        monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
        report_path = tmp_path / "report.md"
        arguments = collector.build_parser().parse_args(
            ["--index", str(tmp_path / "index.json"), "--out", str(report_path)])

        assert collector.ReportCommand(arguments).run() == 0
        rendered = report_path.read_text(encoding="utf-8")
        assert "skipped because an API request failed after its retries: 1" in rendered
        assert "the rest of the run listing: failed 5 times, last with HTTP Error 500" in rendered
        assert "partial sweep" in rendered

    def test_a_sweep_stops_after_too_many_failed_requests(self) -> None:
        """Catches a sweep during an outage waiting through the retries of every run in turn."""
        cap = collector.UsageCollector.MAX_FAILED_REQUESTS
        created = collector.Timestamps.format(collector.Timestamps.now())
        runs = [{"id": run_id, "status": "completed", "created_at": created} for run_id in range(cap + 5)]
        failures = [_ScriptedApi.server_error()] * (collector.GitHubApi.MAX_ATTEMPTS * cap)
        api = _ScriptedApi([_ScriptedApi.body({"workflow_runs": runs})] + failures)
        sweep = collector.UsageCollector(api, collector.UsageIndex())

        sweep.sweep_runs(collector.Timestamps.now() - timedelta(hours=1))

        assert len(sweep.diagnostics["skipped"]) == cap
        assert sweep.diagnostics["partial"]
        assert api.answers == []


class TestTimestamps:
    """Every duration in the report is a subtraction of two parsed timestamps."""

    def test_the_api_format_is_parsed_as_utc(self) -> None:
        """Catches naive datetimes, which raise the moment they meet an aware one."""
        parsed = collector.Timestamps.parse("2026-09-09T05:49:30Z")
        assert parsed == datetime(2026, 9, 9, 5, 49, 30, tzinfo=UTC)

    def test_an_absent_timestamp_is_not_an_error(self) -> None:
        """Catches a sweep that dies on a job the API described without timestamps."""
        assert collector.Timestamps.parse(None) is None
        assert collector.Timestamps.parse("not a timestamp") is None
