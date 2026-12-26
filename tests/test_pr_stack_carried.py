"""Tests of how a pull request keeps the CI result from before a merge that starts no CI (``scripts/pr_stack/carried.py``)."""

import json
from typing import Any, Dict, List, Sequence, Tuple

import pytest

from scripts.pr_stack.carried import CarriedChecks
from scripts.pr_stack.checks import CI_WORKFLOWS, PANTS_WORKFLOWS, parse_pr_snapshot

pytestmark = pytest.mark.base


def _checks(conclusion: str = "SUCCESS") -> List[Dict[str, Any]]:
    """The checks of a complete CI as GitHub lists them."""
    return [{"name": name, "workflowName": name, "status": "COMPLETED", "conclusion": conclusion} for name in (*CI_WORKFLOWS, *PANTS_WORKFLOWS)]


def _filled_in(commits: Dict[str, Tuple[str, str, List[Dict[str, Any]]]], checks: Sequence[Dict[str, Any]] = ()) -> List[str]:
    """Return the results a pull request at the commit ``new`` gets.

    Args:
        commits: The message, the first parent and the checks of each commit GitHub is asked about.
        checks: What GitHub lists for the pull request itself.
    """
    def answer(cmd: Sequence[str]) -> str:
        """Describe a commit; no workflow was started by hand."""
        if "graphql" not in cmd:
            return "[]"
        headline, parent, found = commits[next(part for part in cmd if part.startswith("commit=")).split("=")[1]]
        nodes = [{**check, "checkSuite": {"workflowRun": {"workflow": {"name": check["workflowName"]}}}} for check in found]
        rollup = {"contexts": {"pageInfo": {"hasNextPage": False}, "nodes": nodes}} if nodes else None
        commit = {"messageHeadline": headline, "parents": {"nodes": [{"oid": parent}]}, "statusCheckRollup": rollup}
        return json.dumps({"data": {"repository": {"object": commit}}})

    raw = {"number": 1, "headRefName": "a", "baseRefName": "main", "headRefOid": "new", "statusCheckRollup": list(checks)}
    return [check.conclusion for check in CarriedChecks("o/r", answer).fill_in(parse_pr_snapshot(raw)).checks]


@pytest.mark.parametrize(
    ("message", "counts"),
    [("Merge main after #1 [skip ci]", True), ("Merge #1 into the pull request above it [skip ci]", True), ("Merge main into the pull request [skip ci]", True),
     ("Correct the price [skip ci]", False), ("Merge main after #1", False)],
)
def test_which_commits_keep_the_checks_before_them(message: str, counts: bool) -> None:
    """A change somebody made with ``[skip ci]`` was never tested."""
    assert bool(_filled_in({"new": (message, "old", []), "old": ("x", "older", _checks())})) is counts


def test_the_pants_results_from_before_changed_build_files_do_not_count() -> None:
    """Both sides changed ``tests/BUILD``; the rest of the CI does not read it. A later merge without such a file changes nothing about that."""
    again, plain = (f"Merge main into the pull request{CarriedChecks.ending(True, pants_again)}" for pants_again in (True, False))
    old: Tuple[str, str, List[Dict[str, Any]]] = ("x", "older", _checks())
    assert again.endswith("Pants has to run again [skip ci]")
    assert _filled_in({"new": (again, "old", []), "old": old}) == ["SUCCESS"] * len(CI_WORKFLOWS)
    assert _filled_in({"new": (plain, "merge", []), "merge": (again, "old", []), "old": old}) == ["SUCCESS"] * len(CI_WORKFLOWS)


def test_the_checks_before_ten_merges_count() -> None:
    """The one below changed ten times while only Pants had to run here. A run the label started and skipped says nothing."""
    names = ["new", *(f"merge-{number}" for number in range(9)), "old"]
    commits: Dict[str, Tuple[str, str, List[Dict[str, Any]]]] = {
        name: ("Merge #1 into the pull request above it [skip ci]", parent, []) for name, parent in zip(names, names[1:], strict=False)
    }
    found = _filled_in({**commits, "old": ("x", "older", _checks())}, _checks("SKIPPED")[:1])
    assert found == ["SKIPPED", *["SUCCESS"] * len(_checks())]
