"""The CI result of a pull request whose last commit only merged what others changed: it is the one of the commit before it.

When the CI had succeeded and ``main`` brings in nothing that touches the pull request's own files, the merge is pushed
without a CI run (:mod:`scripts.pr_stack.follow`). GitHub then lists no checks for the pull request, although it was tested.

GitHub also leaves out the runs started by hand, such as those of the Pants workflows. They are looked up by the commit.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, Callable, List, Optional, Sequence

from scripts.pr_stack.checks import CI_WORKFLOWS, PANTS_WORKFLOWS, CheckItem, PullRequestSnapshot, parse_checks


class CarriedChecks:
    """Finds the checks of the last commit before such merges, which it recognizes by their message."""

    MERGE_OF_MAIN = "Merge main after #"
    MERGE_OF_BELOW = "Merge #"
    MERGE_OF_MAIN_ALONE = "Merge main into the pull request"
    #: GitHub starts no workflow for a push whose last commit says this.
    SKIP_CI = " [skip ci]"
    #: Stands in the message when both sides changed a BUILD file: the Pants results from before the merge do not count.
    PANTS_AGAIN = ", Pants has to run again"
    #: How many merges are passed over. A pull request gets one each time the one below it changes and only Pants has to run.
    MAXIMAL_MERGES = 10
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
    def message(cls, merged_number: int, ending: str) -> str:
        """Return the message of a merge of ``main``; the number is that of the pull request merged before."""
        return f"{cls.MERGE_OF_MAIN}{merged_number}{ending}"

    @classmethod
    def message_of_below(cls, below_number: int, ending: str) -> str:
        """Return the message of a merge of the pull request below."""
        return f"{cls.MERGE_OF_BELOW}{below_number} into the pull request above it{ending}"

    @classmethod
    def message_of_main(cls, ending: str) -> str:
        """Return the message of a merge of ``main`` that follows no merge of the stack."""
        return f"{cls.MERGE_OF_MAIN_ALONE}{ending}"

    @classmethod
    def ending(cls, keeps_ci: bool, pants_again: bool) -> str:
        """Return what each of these messages ends with; ``pants_again`` counts only for a merge that keeps the CI result."""
        return f"{cls.PANTS_AGAIN if pants_again else ''}{cls.SKIP_CI}" if keeps_ci else ""

    @classmethod
    def _keeps_the_result(cls, headline: str) -> bool:
        """Return whether a commit's first line is one the messages write for a merge that keeps the CI result."""
        return headline.startswith((cls.MERGE_OF_MAIN, cls.MERGE_OF_BELOW, cls.MERGE_OF_MAIN_ALONE)) and headline.endswith(cls.SKIP_CI)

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

    def _runs_by_hand(self, commit: str) -> List[CheckItem]:
        """Return the runs of the Pants workflows that were started by hand on a commit, each as one check."""
        path = f"repos/{self.owner}/{self.name}/actions/runs?head_sha={commit}&event=workflow_dispatch&per_page=100"
        runs = json.loads(self._run(["gh", "api", "--jq", "[.workflow_runs[] | {id, name, status, conclusion, html_url}]", path]) or "[]")
        return [
            CheckItem(
                name=run["name"], workflow=run["name"], status=run["status"].upper(), conclusion=(run["conclusion"] or "").upper(),
                details_url=run["html_url"], run_id=run["id"], job_id=None,
            )
            for run in runs if run["name"] in PANTS_WORKFLOWS
        ]

    def fill_in(self, pull_request: PullRequestSnapshot) -> PullRequestSnapshot:
        """Return the pull request with every check its content got, also those GitHub does not list for its last commit.

        Example: the CI succeeded on commit A, and ``follow`` added commit B, which merges ``main``. The Pants tests were
        started by hand on B. The pull request ends at B and gets the checks of A and the run on B. With any other last
        commit it gets only the runs by hand on that one.

        A run by hand is looked up also when nothing is missing: it may have failed after the pull request's own succeeded.
        The Pants results from before a merge that says :attr:`PANTS_AGAIN` are left out, so that these workflows run again.

        Args:
            pull_request: The pull request with the checks of its last commit.
        """
        commit = pull_request.head_sha
        if not commit:
            return pull_request
        pants_again = False
        for step in range(self.MAXIMAL_MERGES + 1):
            before = [*(parse_checks(self._checks(commit)) if step else ()), *self._runs_by_hand(commit)]
            counted = [check for check in before if not (pants_again and check.workflow in PANTS_WORKFLOWS)]
            pull_request = replace(pull_request, checks=(*pull_request.checks, *counted))
            if any(check.workflow in CI_WORKFLOWS and check.conclusion != "SKIPPED" for check in pull_request.checks):
                break
            found = self._commit(commit)
            if not self._keeps_the_result(found["messageHeadline"]):
                break
            pants_again = pants_again or self.PANTS_AGAIN in found["messageHeadline"]
            commit = found["parents"]["nodes"][0]["oid"]
        return pull_request
