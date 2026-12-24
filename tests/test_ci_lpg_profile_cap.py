"""Tests for scripts/ci_lpg_profile_cap.py: which computed households a CI run may have, and what it tells about the others."""

import json
import pathlib
from typing import Any, Dict, List

import pytest

from scripts.ci_lpg_profile_cap import ProfileCap, main
from tests.lpg.test_calcspec import chr01_calcspec

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class Counts:
    """Writes the counts the jobs of a run upload, one folder per job, as the closing job downloads them."""

    @staticmethod
    def line(seed: int, source: str = "PYLPG_SERVICE", test: str = "") -> Dict[str, Any]:
        """Return the line of one computed household; without a test it is the profile store's, with one the session's."""
        line: Dict[str, Any] = {"calcspec": json.loads(chr01_calcspec(seed).canonical_json()), "source": source}
        return {**line, "test": test} if test else line

    @staticmethod
    def write(folder: pathlib.Path, **jobs: List[Dict[str, Any]]) -> pathlib.Path:
        """Write each job's lines to its folder and return the folder of all."""
        for job, lines in jobs.items():
            target = folder / f"lpg-counts-{job}" / job
            target.mkdir(parents=True)
            (target / "README.txt").write_text("A job that had nothing computed uploads this alone.", encoding="utf-8")
            for number, line in enumerate(lines):
                (target / f"{number}.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
        return folder


def judged(folder: pathlib.Path, cap: int = 5) -> int:
    """Run the script as the closing job does and return its exit code."""
    return main(["--counts", str(folder), "--cap", str(cap)])


def test_the_cap_counts_a_household_once_however_many_jobs_asked_for_it(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture) -> None:
    """Catches a cap per job instead of one per run, or one household counted for the store's line and the session's."""
    counts = Counts.write(
        tmp_path,
        base=[Counts.line(1), Counts.line(1, test="tests/test_a.py::test_a"), Counts.line(2)],
        assemblies=[Counts.line(1), Counts.line(3), Counts.line(4)],
        golden=[Counts.line(5)],
        empty=[],
    )

    assert judged(counts, cap=5) == 0
    printed = capsys.readouterr().out
    assert "5 newly computed by the service, cap 5" in printed and "Counted over 4 job(s)" in printed
    assert "tests/test_a.py::test_a (lpg-counts-base)" in printed and "::error" not in printed

    assert judged(counts, cap=4) == 1
    assert "::error title=LoadProfileGenerator households::The service had to compute 5 households anew, more than the cap of 4" in capsys.readouterr().out


def test_a_household_the_service_only_delivers_is_not_counted(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture) -> None:
    """Catches a cap reached by downloads: with an empty inputs cache every job fetches households computed long ago."""
    delivered = [{**Counts.line(seed), "newly_computed": False, "test": None} for seed in (1, 2, 3)]
    computed = {**Counts.line(4), "newly_computed": True, "test": None}
    counts = Counts.write(tmp_path, base=[*delivered, computed])

    assert judged(counts, cap=1) == 0
    printed = capsys.readouterr().out
    assert "1 newly computed by the service, cap 1" in printed and "seed 4" in printed and "seed 1" not in printed
    assert "asked for by lpg-counts-base, outside a test" in printed


def test_only_the_smoke_test_may_compute_a_household_on_the_runner(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture) -> None:
    """Catches a local computation of another test, of a script or a child process, or of a source nobody has thought of."""
    allowed = Counts.line(1, "LOCAL_PYLPG", ProfileCap.LOCAL_TEST)
    of_the_profile_store = Counts.line(1, "LOCAL_PYLPG", f"{ProfileCap.LOCAL_TEST} (call)")
    assert judged(Counts.write(tmp_path / "smoke", local=[allowed, of_the_profile_store])) == 0

    for number, line in enumerate(
        (Counts.line(1, "LOCAL_PYLPG", "tests/test_b.py::test_b"), Counts.line(1, "LOCAL_PYLPG"), Counts.line(1, "ANOTHER_SOURCE")), start=1
    ):
        assert judged(Counts.write(tmp_path / str(number), local=[allowed], other=[line])) == 1
    printed = capsys.readouterr().out
    assert "CHR01 Couple both at Work, seed 1, from 2021-01-01, LPG11.0.0 was computed on the runner itself, by tests/test_b.py::test_b" in printed
    assert "by lpg-counts-other, outside a test" in printed


def test_a_run_whose_counts_are_missing_or_broken_does_not_pass(tmp_path: pathlib.Path) -> None:
    """Catches a lost artifact or a changed line format read as "nothing was computed"."""
    assert judged(tmp_path / "nothing") == 1
    (tmp_path / "empty").mkdir()
    assert judged(tmp_path / "empty") == 1

    for number, broken in enumerate(('{"calcspec": {}}', "[]", "no json")):
        folder = tmp_path / f"broken{number}" / "job"
        folder.mkdir(parents=True)
        (folder / "1.jsonl").write_text(broken + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="holds a line that is no count of a computed household"):
            judged(folder.parent)


def test_the_report_goes_to_the_jobs_summary(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a failure whose reason stands only in a log nobody opens."""
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    judged(Counts.write(tmp_path / "counts", base=[Counts.line(1), Counts.line(2)]), cap=1)

    text = summary.read_text(encoding="utf-8")
    assert "2 newly computed by the service, cap 1" in text and "**The service had to compute 2 households anew" in text
