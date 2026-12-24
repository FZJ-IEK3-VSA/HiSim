"""The access to GitHub the commands of this package share."""

from __future__ import annotations

import json
from typing import List

from scripts.pr_stack.checks import PullRequestSnapshot, parse_pr_snapshot
from scripts.pr_stack_roller import GitHubClient


class StackClient(GitHubClient):
    """The roller's access to GitHub, with the listing of the open pull requests."""

    #: The label that tells the owner a pull request can be merged; ``next`` keeps it true, the others take it off.
    READY_LABEL = "ready to merge"
    #: The commit status that shows the CI result on a commit GitHub lists no checks for.
    CI_STATUS = "CI of this content"

    def show_ci_result(self, commit: str, run: str) -> None:
        """Show on a commit that the CI succeeded on its content, with a link to the run.

        Without it the page of a pull request whose last commit only merged ``main`` shows no CI at all.
        """
        self._run_checked(["gh", "api", "-X", "POST", f"repos/{self.repo}/statuses/{commit}", "-f", "state=success", "-f", f"context={self.CI_STATUS}",
                           "-f", "description=Every required workflow succeeded; the link leads to the tests", "-f", f"target_url={run}"])

    def open_pull_requests(self) -> List[PullRequestSnapshot]:
        """List every open pull request in ascending order, without its checks."""
        out = self._run_checked(
            ["gh", "pr", "list", "--repo", self.repo, "--state", "open", "--limit", "1000",
             "--json", "number,headRefName,baseRefName,headRefOid,state,isDraft,labels"]
        )
        return sorted((parse_pr_snapshot(item) for item in json.loads(out)), key=lambda pull_request: pull_request.number)
