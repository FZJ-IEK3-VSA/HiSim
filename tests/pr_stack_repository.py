"""A small repository with a stack of pull requests and the GitHub that serves it, for the tests of ``scripts/pr_stack``."""

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Sequence

from scripts.pr_stack.checkout import Checkout
from scripts.pr_stack.checks import CI_WORKFLOWS, PANTS_WORKFLOWS
from scripts.pr_stack.follow import Follower, FollowClient


def ci_checks(conclusion: str = "SUCCESS") -> List[Dict[str, Any]]:
    """The checks of a complete CI as ``gh pr view`` lists them."""
    return [
        {"name": name, "workflowName": name, "status": "COMPLETED", "conclusion": conclusion, "detailsUrl": "https://github.com/o/r/actions/runs/5/job/2"}
        for name in (*CI_WORKFLOWS, *PANTS_WORKFLOWS)
    ]


def unfinished_checks(*workflows: str) -> List[Dict[str, Any]]:
    """The checks of a complete CI in which some workflows still run."""
    return [{**check, "status": "IN_PROGRESS", "conclusion": ""} if check["name"] in workflows else check for check in ci_checks()]


def cancelled_checks(*workflows: str) -> List[Dict[str, Any]]:
    """The checks of a complete CI in which some workflows were cancelled."""
    return [{**check, "conclusion": "CANCELLED"} if check["name"] in workflows else check for check in ci_checks()]


class Stack:
    """A repository with ``main`` and three pull requests on top of each other, and the GitHub that serves it.

    Pull request 1 changes the first line of ``text``, pull request 2, on top of it, the last one, and pull request 3 the
    third one.
    """

    LINES = [f"line {number}" for number in range(9)]

    def __init__(self, folder: Path) -> None:
        """Create the repository, its clone and both branches."""
        self.remote = folder / "remote.git"
        self.clone = folder / "clone"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.remote), str(self.clone)], check=True, capture_output=True)
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.org")
        self.git("commit", "-q", "--allow-empty", "-m", "start")
        self.commit("main", 0, "line 0")
        self.pull_requests: Dict[int, Dict[str, Any]] = {}
        self.merge_commits: Dict[int, str] = {}
        self.changed_bases: List[str] = []
        self.label_changes: List[str] = []
        #: The workflows started by hand with the commit each ran on, and the commits whose CI result was shown.
        self.started: List[str] = []
        self.shown: List[str] = []
        #: The Pants workflows that succeeded after a start by hand, by commit.
        self.by_hand: Dict[str, List[str]] = {}
        #: How many of the next answers fail, and how many still name the commit before a push.
        self.failing_answers = 0
        self.late_answers = 0
        self.heads_before: Dict[int, str] = {}
        for number, base, line in ((1, "main", 0), (2, "branch-1", 8), (3, "branch-2", 2)):
            self.git("switch", "-q", "-c", f"branch-{number}", base)
            self.commit(f"branch-{number}", line, f"changed by {number}")
            self.pull_requests[number] = {
                "number": number, "headRefName": f"branch-{number}", "baseRefName": base, "state": "OPEN", "isDraft": False,
                "labels": [], "statusCheckRollup": ci_checks(), "mergeable": "MERGEABLE",
            }

    def git(self, *args: str) -> str:
        """Run git in the clone."""
        return subprocess.run(["git", "-C", str(self.clone), *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, branch: str, line: int, text: str, file: str = "text") -> None:
        """Replace one line of a file on a branch and push it."""
        self.git("switch", "-q", branch)
        path = self.clone / file
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else list(self.LINES)
        lines[line] = text
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.git("add", file)
        self.git("commit", "-q", "--allow-empty", "-m", text)
        self.git("push", "-q", "origin", branch)

    def merge(self, number: int = 1, squash: bool = True) -> None:
        """Merge a pull request into ``main`` the way GitHub does; its branch is deleted, the commits stay known as its head."""
        head = self.head(number)
        self.pull_requests[number]["headRefOid"] = head
        self.git("push", "-q", "origin", f"{head}:refs/pull/{number}/head", f":refs/heads/branch-{number}")
        self.git("switch", "-q", "main")
        if squash:
            self.git("merge", "-q", "--squash", head)
            self.git("commit", "-q", "-m", "squashed")
        else:
            self.git("merge", "-q", "--no-ff", "-m", "merged", head)
        self.git("push", "-q", "origin", "main")
        self.pull_requests[number]["state"] = "MERGED"
        self.merge_commits[number] = self.git("rev-parse", "main")

    def head(self, number: int) -> str:
        """Return the last commit of a pull request on the remote."""
        return self.git("ls-remote", "origin", f"refs/heads/branch-{number}").split()[0]

    def _answer_about_commit(self, commit: str, after: str) -> Dict[str, Any]:
        """Answer the question of :class:`CarriedChecks` about a commit, in two pages; only the first commit of branch 2 was tested."""
        self.git("fetch", "-q", "origin")
        nodes = [{**check, "checkSuite": {"workflowRun": {"workflow": {"name": check["workflowName"]}}}} for check in ci_checks()]
        tested = commit == self.git("rev-parse", "branch-2")
        pages = {
            "": {"pageInfo": {"hasNextPage": True, "endCursor": "second"}, "nodes": nodes[:1]},
            "second": {"pageInfo": {"hasNextPage": False}, "nodes": nodes[1:]},
        }
        return {
            "messageHeadline": self.git("log", "-1", "--format=%s", commit),
            "parents": {"nodes": [{"oid": self.git("rev-parse", f"{commit}^1")}]},
            "statusCheckRollup": {"contexts": pages[after]} if tested else None,
        }

    def _answer_about_pull_request(self, number: int) -> Dict[str, Any]:
        """Describe a pull request; after a push the first ``late_answers`` still name the commit and the checks before it."""
        item = self.pull_requests[number]
        if item["state"] != "OPEN":
            return {"mergeCommit": {"oid": self.merge_commits.get(number)}, **item}
        head = self.head(number)
        self.git("push", "-q", "-f", "origin", f"{head}:refs/pull/{number}/head")  # GitHub keeps this reference at the last commit
        before = self.heads_before.get(number, head)
        if head != before and self.late_answers:
            self.late_answers -= 1
            return {**item, "headRefOid": before}
        return {**item, "headRefOid": head, "statusCheckRollup": item["statusCheckRollup"] if head == before else []}

    def answer(self, cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """Answer one command like ``gh``."""
        out: Any = ""
        if self.failing_answers:
            self.failing_answers -= 1
            return subprocess.CompletedProcess(list(cmd), 1, "", "HTTP 502")
        if cmd[1:3] == ["pr", "view"]:
            out = self._answer_about_pull_request(int(cmd[3]))
        elif cmd[1:3] == ["pr", "list"] and "merged" in cmd:
            assert cmd[cmd.index("--base") + 1] == "main"
            out = [
                {"number": number, "headRefOid": item["headRefOid"], "mergeCommit": {"oid": self.merge_commits[number]}}
                for number, item in self.pull_requests.items() if item["state"] == "MERGED"
            ]
        elif cmd[1:3] == ["pr", "list"]:
            out = [self._answer_about_pull_request(number) for number, item in self.pull_requests.items() if item["state"] == "OPEN"]
        elif cmd[1:3] == ["api", "graphql"]:
            fields = dict(item.split("=", 1) for item in cmd if "=" in item)
            out = {"data": {"repository": {"object": self._answer_about_commit(fields["commit"], fields.get("after", ""))}}}
        elif cmd[1:4] == ["api", "-X", "PATCH"]:
            number = int(cmd[4].rsplit("/", 1)[1])
            self.changed_bases.append(f"{cmd[4]} {cmd[6]}")
            self.pull_requests[number]["baseRefName"] = "main"
            self.heads_before[number] = self.head(number)
        elif "/actions/runs?head_sha=" in cmd[-1]:
            names = self.by_hand.get(cmd[-1].split("head_sha=")[1].split("&")[0], [])
            out = [{"id": 9, "name": name, "status": "completed", "conclusion": "success", "html_url": "https://x"} for name in names]
        elif cmd[1:3] == ["workflow", "run"]:
            self.started.append(f"{cmd[3]} {self.git('ls-remote', 'origin', cmd[cmd.index('--ref') + 1]).split()[0]}")
        elif "/statuses/" in " ".join(cmd):
            self.shown.append(cmd[4].rsplit("/", 1)[1])
        elif "/actions/runners" in cmd[-1]:
            return subprocess.CompletedProcess(list(cmd), 0, "1", "")
        elif "--paginate" in cmd:  # the files and events of a pull request the panel need not see
            return subprocess.CompletedProcess(list(cmd), 0, "", "")
        elif cmd[1] == "api":
            self.label_changes.append(f"{cmd[3]} {cmd[4].split('/issues/')[1]}")
        return subprocess.CompletedProcess(list(cmd), 0, json.dumps(out), "")

    def follower(self, dry_run: bool = False) -> Follower:
        """Return the command, looking at this repository and this GitHub without pauses."""
        client = FollowClient(repo="o/r", runner=self.answer)
        client.SECONDS_BETWEEN_LOOKS = 0.0  # type: ignore[misc]
        return Follower(client, Checkout(self.clone), dry_run)

    def follow(self, dry_run: bool = False) -> Dict[str, Any]:
        """Take one step after the merge of pull request 1 and return its only report."""
        (report,), settled = self.follower(dry_run).step([1, 2])
        assert settled == 1
        return report


def ready_to_test(stack: Stack, *numbers: int) -> None:
    """Give pull requests the label of a review, without which no CI starts, and the one that asks for the CI."""
    for number in numbers:
        stack.pull_requests[number]["labels"] = [{"name": "reviewed: opus"}, {"name": "run-ci"}]


def look_once(stack: Stack) -> Dict[str, Any]:
    """Let the command look once whether a CI run can start."""
    return stack.follower().ci_starter.start_next()
