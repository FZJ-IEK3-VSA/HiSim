"""The CI result of a pull request whose last commit only merged ``main``: it is the one of the commit before it.

When the CI had succeeded and ``main`` brings in nothing that touches the pull request's own files, the merge is pushed
without a CI run (:mod:`scripts.pr_stack.follow`). GitHub then lists no checks for the pull request, although it was tested.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, Callable, List, Optional, Sequence

from scripts.pr_stack.checks import PullRequestSnapshot, classify_pr, parse_checks


class CarriedChecks:
    """Finds the checks of the last commit before such merges, which it recognizes by their message."""

    MERGE_OF_MAIN = "Merge main after #"
    #: GitHub starts no workflow for a push whose last commit says this.
    SKIP_CI = " [skip ci]"
    #: How many merges are passed over; each merge below a pull request adds at most one.
    MAXIMAL_STEPS = 5
    QUERY = """query($owner: String!, $name: String!, $commit: GitObjectID!, $after: String) {
      repository(owner: $owner, name: $name) { object(oid: $commit) { ... on Commit {
        messageHeadline
        parents(first: 1) { nodes { oid } }
        statusCheckRollup { contexts(first: 100, after: $after) {
          pageInfo { hasNextPage endCursor }
          nodes { __typename
            ... on CheckRun { name status conclusion detailsUrl checkSuite { workflowRun { workflow { name } } } }
            ... on StatusContext { context state } } } }
      } } } }"""

    def __init__(self, repo: str, run: Callable[[Sequence[str]], str]) -> None:
        """Hold the repository (``owner/name``) and the function that runs a ``gh`` command and returns its output."""
        self.owner, self.name = repo.split("/")
        self._run = run

    @classmethod
    def message(cls, merged_number: int) -> str:
        """Return the message of a merge that keeps the CI result; the number is that of the pull request merged before."""
        return f"{cls.MERGE_OF_MAIN}{merged_number}{cls.SKIP_CI}"

    @classmethod
    def _keeps_the_result(cls, headline: str) -> bool:
        """Return whether a commit's first line is one :meth:`message` writes."""
        return headline.startswith(cls.MERGE_OF_MAIN) and headline.endswith(cls.SKIP_CI)

    def _commit(self, commit: str, after: Optional[str] = None) -> dict[str, Any]:
        """Ask GitHub for a commit: its message, its first parent and one page of its checks."""
        cmd = ["gh", "api", "graphql", "-f", f"query={self.QUERY}", "-f", f"owner={self.owner}", "-f", f"name={self.name}", "-f", f"commit={commit}"]
        answer = json.loads(self._run(cmd + (["-f", f"after={after}"] if after else [])))
        found: dict[str, Any] = answer["data"]["repository"]["object"]
        return found

    def _checks(self, commit: str) -> List[dict[str, Any]]:
        """Return every check of a commit in the form ``gh pr view`` lists them."""
        checks: List[dict[str, Any]] = []
        after: Optional[str] = None
        while True:
            rollup = self._commit(commit, after)["statusCheckRollup"]
            if not rollup:
                return checks
            page = rollup["contexts"]
            for node in page["nodes"]:
                run = (node.get("checkSuite") or {}).get("workflowRun") or {}
                checks.append({**node, "workflowName": (run.get("workflow") or {}).get("name", "")})
            if not page["pageInfo"]["hasNextPage"]:
                return checks
            after = page["pageInfo"]["endCursor"]

    def fill_in(self, pull_request: PullRequestSnapshot) -> PullRequestSnapshot:
        """Return the pull request with the checks its content got, when the CI did not run on its last commit.

        Example: the CI succeeded on commit A, and ``follow`` added commit B, which merges ``main``. The pull request ends at
        B and gets the checks of A. With any other last commit, or a CI run of its own, it stays as it is.

        Args:
            pull_request: The pull request with the checks of its last commit.
        """
        commit = pull_request.head_sha
        if not commit or classify_pr(pull_request).phase != "IDLE":
            return pull_request
        for _ in range(self.MAXIMAL_STEPS):
            found = self._commit(commit)
            if not self._keeps_the_result(found["messageHeadline"]):
                break
            commit = found["parents"]["nodes"][0]["oid"]
            earlier = replace(pull_request, checks=parse_checks(self._checks(commit)))
            if classify_pr(earlier).phase != "IDLE":
                return earlier
        return pull_request
