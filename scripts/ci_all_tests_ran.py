#!/usr/bin/env python3
"""Fail when a test of the repository was not run, or was skipped, without anybody having said that it may be.

A green run says that nothing failed. It does not say that everything ran: a test file no target names, a test that
disappears because a file is missing in the sandbox of Pants, and a test that skips itself there all leave the run green.
The closing job ``all tests ran`` of the workflow ``tests (pants)`` compares two lists::

    python3 scripts/ci_all_tests_ran.py --collected collected-tests.txt --reports test-reports

- What should run: the output of ``pytest --collect-only -q`` on the full checkout.
- What ran: the JUnit reports of all jobs. Pants writes them for results from its cache too.

A test that is in the first list and in no report is a fault, and so is one that was skipped everywhere, unless
:attr:`Exceptions.SKIPS` names its file and reason. A failed test is not this script's business: its own job is red.

The script needs the standard library only. It runs on the runner without HiSim installed.
"""

from __future__ import annotations

import argparse
import re
import sys
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, Dict, List, Optional, Sequence, Set


class IncompleteListError(Exception):
    """One of the two lists cannot be read completely, so that nothing can be compared."""


class Exceptions:
    """The tests that need not run in this workflow, each with its reason."""

    #: Test files that run elsewhere, and where.
    FILES: ClassVar[Dict[str, str]] = {
        "tests/test_lpg_households_of_the_service.py": "downloads from the pylpg service on purpose; the workflow tests runs it",
    }
    #: Test files with a skip that is right in CI, and a part of the reason the skip gives.
    SKIPS: ClassVar[Dict[str, str]] = {
        "tests/economics/test_staged_inputs_sensitivity.py": "year 0 after the price basis year",
        "tests/renovisor/test_cache_directories.py": "this user is not bound by directory permissions",
        "tests/renovisor/test_contract.py": "is not a git clone on this machine",
        "tests/test_write_guard.py": "root writes into read-only directories",
    }


@dataclass(frozen=True)
class TestName:
    """One test, named the same whether it comes from pytest's list or from a JUnit report."""

    #: pytest collects classes called ``Test*``; this one is none.
    __test__: ClassVar[bool] = False

    #: The module and the classes, joined by dots: ``tests.test_building.TestWindows``.
    place: str
    #: The function with its parameters: ``test_a_window_loses_heat[60]``.
    name: str

    @classmethod
    def of_node_id(cls, node_id: str) -> "TestName":
        """Return the name of a line of pytest's list.

        Example: ``tests/test_a.py::TestB::test_c[x::y]`` is ``test_c[x::y]`` in ``tests.test_a.TestB``. The parameters
        may hold any character, so only what stands before the first bracket is taken apart.

        Args:
            node_id: The line.
        """
        path, _, rest = node_id.partition("::")
        without_parameters, bracket, parameters = rest.partition("[")
        *classes, function = without_parameters.split("::")
        return cls(".".join([path.removesuffix(".py").replace("/", "."), *classes]), function + bracket + parameters)


@dataclass
class Comparison:
    """What should have run against what did."""

    #: The file of every test that should run.
    expected: Dict[TestName, str]
    #: The tests that ran in at least one job, whatever came out.
    ran: Set[TestName] = field(default_factory=set)
    #: The tests that were skipped, with the reason of one of the skips.
    skipped: Dict[TestName, str] = field(default_factory=dict)

    @staticmethod
    def read_collected(text: str) -> Dict[TestName, str]:
        """Return the tests of pytest's list with their files.

        Args:
            text: The output of ``pytest --collect-only -q``: one line per test and a last line with their number.

        Raises:
            IncompleteListError: If the number in the last line is another one than that of the lines.
        """
        lines = [line for line in text.splitlines() if re.match(r"tests/[^\s:]+\.py::", line)]
        total = re.search(r"^=*\s*(\d+)(?:/\d+)? tests? collected", text, flags=re.MULTILINE)
        if total is None or int(total.group(1)) != len(lines):
            raise IncompleteListError(f"{len(lines)} tests were read, and pytest says: {total.group(0) if total else 'nothing about their number'}")
        return {TestName.of_node_id(line): line.partition("::")[0] for line in lines}

    def add_report(self, report: Path) -> None:
        """Enter the tests of one JUnit report.

        A test that is expected to fail (``xfail``) stands there as skipped, although it ran, and counts as run.

        Args:
            report: The XML file.
        """
        for case in ElementTree.parse(report).iter("testcase"):
            test = TestName(case.get("classname", ""), case.get("name", ""))
            skip = case.find("skipped")
            if skip is None or skip.get("type") == "pytest.xfail":
                self.ran.add(test)
            else:
                self.skipped[test] = skip.get("message", "")

    def faults(self) -> Dict[str, List[str]]:
        """Return what went wrong per test file: which tests did not run, and which were skipped and why."""
        faults: Dict[str, List[str]] = {}
        for test, file in self.expected.items():
            if test in self.ran or file in Exceptions.FILES:
                continue
            reason: Optional[str] = self.skipped.get(test)
            if reason is None:
                faults.setdefault(file, []).append(f"{test.name}: not run by any job")
            elif file not in Exceptions.SKIPS or Exceptions.SKIPS[file] not in reason:
                faults.setdefault(file, []).append(f"{test.name}: skipped, {reason}")
        return faults


def main(arguments: Optional[Sequence[str]] = None) -> int:
    """Compare the two lists, print the result and return 1 when a test is missing.

    Args:
        arguments: The command line, by default that of the process.
    """
    parser = argparse.ArgumentParser(description="Fail when a test was not run or was skipped without a stated reason.")
    parser.add_argument("--collected", type=Path, required=True, help="the output of pytest --collect-only -q")
    parser.add_argument("--reports", type=Path, required=True, help="the folder with the JUnit reports, searched with its subfolders")
    options = parser.parse_args(arguments)

    comparison = Comparison(Comparison.read_collected(options.collected.read_text(encoding="utf-8")))
    reports = sorted(options.reports.rglob("*.xml"))
    if not reports:
        raise IncompleteListError(f"there is no report under {options.reports}")
    for report in reports:
        comparison.add_report(report)

    faults = comparison.faults()
    for file, tests in sorted(faults.items()):
        print(f"{file}: {len(tests)} tests\n  " + "\n  ".join(tests[:5]) + ("\n  ..." if len(tests) > 5 else ""))
    number = sum(len(tests) for tests in faults.values())
    print(f"{len(comparison.expected)} tests should run, {len(comparison.expected.keys() & comparison.ran)} ran in {len(reports)} reports, {number} are missing.")
    if faults:
        print("::error::Tests were not run. Give the file the tag repo_lint in its BUILD file if it reads the repository; see system_docs/testing.md.")
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main())
