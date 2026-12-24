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

    def open_pull_requests(self) -> List[PullRequestSnapshot]:
        """List every open pull request in ascending order, without its checks."""
        out = self._run_checked(
            ["gh", "pr", "list", "--repo", self.repo, "--state", "open", "--limit", "1000",
             "--json", "number,headRefName,baseRefName,headRefOid,state,isDraft,labels"]
        )
        return sorted((parse_pr_snapshot(item) for item in json.loads(out)), key=lambda pull_request: pull_request.number)
