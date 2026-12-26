#!/usr/bin/env python3
"""Adds up the LoadProfileGenerator households the jobs of one CI workflow run had computed, and fails above a cap.

A change that alters many calcspecs makes the backend's workers compute every household of the test suite anew. The cap is an
alarm for the review of such a change. It prevents no computation: when it fails, the service has computed the households, so a
repeated run passes. The closing job of every workflow that runs simulations, ``lpg-profile-cap`` or, in ``tests (pants)``, ``closing checks``,
calls this script on what the jobs uploaded::

    python3 scripts/ci_lpg_profile_cap.py --counts counts --cap 5

``counts`` holds one folder per job, named after it, with JSON lines of two origins: the profile store's own count
(``<cache>/lpg/newly_computed/*.jsonl``) and the test session's (``--lpg-counts-out``), which also names the test. A line is
``{"calcspec": {...}, "source": "PYLPG_SERVICE" or "LOCAL_PYLPG", "newly_computed": true, "test": "..."}``. A line with
``"newly_computed": false`` is a household the service had computed before and only delivered, so it is left out. A line
without the field is a computed household.

The run fails when

- the service had to compute more distinct households than the cap (one household asked for by five jobs is one), or
- anything but the local smoke test (:attr:`ProfileCap.LOCAL_TEST`) computed a household on the runner itself, or
- there is no job's folder at all, so that nothing was checked.

The script needs the standard library only. It runs on the runner without HiSim installed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Dict, List, Optional, Sequence, Set, Tuple


@dataclass(frozen=True)
class ComputedHousehold:
    """One line of a count: a household that was computed, by whom and for what."""

    #: The calcspec as one JSON string with sorted keys, so that equal ones compare equal.
    calcspec: str
    #: ``PYLPG_SERVICE`` or ``LOCAL_PYLPG``.
    source: str
    #: The folder the line came in: the artifact's name, or the upload's scope where the run has a single artifact.
    job: str
    #: The test it was computed for, or an empty string outside a test. A child process of a test has that test's id.
    test: str

    @property
    def household(self) -> str:
        """The household, seed, first day and release, as the report names them."""
        fields = json.loads(self.calcspec)
        name = (fields.get("household") or {}).get("name", "unknown household")
        return f"{name}, seed {fields.get('random_seed')}, from {fields.get('first_day')}, {fields.get('lpg_release')}"

    @property
    def asked_by(self) -> str:
        """The test and the job, as the report names them."""
        return f"{self.test} ({self.job})" if self.test else f"{self.job}, outside a test"


class ProfileCap:
    """Reads the counts and judges them."""

    #: The source name of the backend's service.
    SERVICE: ClassVar[str] = "PYLPG_SERVICE"

    #: The one test that may compute a household on the runner.
    LOCAL_TEST: ClassVar[str] = "tests/test_lpg_local_smoke.py::test_the_local_load_profile_generator_computes_one_household"

    #: What pytest appends to a test's id in PYTEST_CURRENT_TEST, which the profile store records: ``... (call)``.
    PHASE_SUFFIX: ClassVar[str] = r" \((setup|call|teardown)\)$"

    @classmethod
    def read(cls, counts: Path) -> List[ComputedHousehold]:
        """Return the line of every computed household below a folder that holds one folder per job.

        A household the service only delivered (``"newly_computed": false``) is left out.

        Args:
            counts: the folder.

        Returns:
            List[ComputedHousehold]: the lines, in the order of the files' names.

        Raises:
            ValueError: naming the file, if a line is not a count's.
        """
        computed = []
        for path in sorted(counts.rglob("*.jsonl")):
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    fields = json.loads(line)
                    calcspec, source = fields["calcspec"], fields["source"]
                except (ValueError, KeyError, TypeError) as error:
                    raise ValueError(f"{path} holds a line that is no count of a computed household: {line[:200]!r}") from error
                if not fields.get("newly_computed", True):
                    continue
                job = path.relative_to(counts).parts[0]
                test = re.sub(cls.PHASE_SUFFIX, "", fields.get("test") or "")
                computed.append(ComputedHousehold(json.dumps(calcspec, sort_keys=True), source, job, test))
        return computed

    @classmethod
    def newly_computed_by_the_service(cls, computed: Sequence[ComputedHousehold]) -> Dict[str, List[ComputedHousehold]]:
        """Return the lines of the service by calcspec: its length is what the cap limits."""
        by_calcspec: Dict[str, List[ComputedHousehold]] = {}
        for one in computed:
            if one.source == cls.SERVICE:
                by_calcspec.setdefault(one.calcspec, []).append(one)
        return by_calcspec

    @classmethod
    def forbidden_local(cls, computed: Sequence[ComputedHousehold]) -> List[ComputedHousehold]:
        """Return the local computations that are not the smoke test's.

        A line of any source but the service counts as local, so a new source cannot slip past the check.
        """
        return [one for one in computed if one.source != cls.SERVICE and one.test != cls.LOCAL_TEST]

    @classmethod
    def report(cls, computed: Sequence[ComputedHousehold], jobs: Sequence[str], cap: int) -> Tuple[List[str], List[str]]:
        """Return the report as lines of Markdown, and the reasons to fail, none for a run within the rules.

        Args:
            computed: every line.
            jobs: the names of the jobs that uploaded a count, an empty one included.
            cap: how many distinct households the service may compute anew.
        """
        new = cls.newly_computed_by_the_service(computed)
        local = cls.forbidden_local(computed)
        lines = [f"### LoadProfileGenerator households: {len(new)} newly computed by the service, cap {cap}", ""]
        lines += [f"Counted over {len(jobs)} job(s): {', '.join(jobs) or 'none'}.", ""]
        for calcspec_lines in new.values():
            askers: Set[str] = {one.asked_by for one in calcspec_lines}
            lines.append(f"- {calcspec_lines[0].household}: asked for by {'; '.join(sorted(askers))}")
        reasons = []
        if not jobs:
            reasons.append("No job uploaded a count, so nothing was checked.")
        if len(new) > cap:
            reasons.append(
                f"The service had to compute {len(new)} households anew, more than the cap of {cap}. If the change is meant to alter "
                "them, run this workflow again: the service keeps what it computed, so the next run has nothing new (system_docs/testing.md)."
            )
        reasons += [
            f"{one.household} was computed on the runner itself, by {one.asked_by}. Only {cls.LOCAL_TEST} may do that."
            for one in local
        ]
        return lines + [f"- **{reason}**" for reason in reasons], reasons


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Judge the counts of one workflow run; the report goes to the log and, in CI, to the job's summary."""
    parser = argparse.ArgumentParser(description="Fail a CI run that had too many LoadProfileGenerator households computed.")
    parser.add_argument("--counts", type=Path, required=True, help="the folder with one folder of counts per job")
    parser.add_argument("--cap", type=int, required=True, help="how many distinct households the service may compute anew")
    arguments = parser.parse_args(argv)
    jobs = sorted(path.name for path in arguments.counts.iterdir() if path.is_dir()) if arguments.counts.is_dir() else []
    lines, reasons = ProfileCap.report(ProfileCap.read(arguments.counts), jobs, arguments.cap)
    print("\n".join(lines))
    for reason in reasons:
        print(f"::error title=LoadProfileGenerator households::{reason}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as file:
            file.write("\n".join(lines) + "\n")
    return 1 if reasons else 0


if __name__ == "__main__":
    sys.exit(main())
