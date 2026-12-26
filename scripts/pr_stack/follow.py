"""The command ``follow``: after a merge into ``main``, prepare the next pull request of the stack for its own.

After a squash merge ``main`` holds the merged changes as one new commit, while the next pull request still holds them as
the original commits. Git sees them twice and reports conflicts that are none. ``follow`` merges ``main`` into the next
pull request with the merged one's last commit as the common base, so that only what the pull request itself changed is
applied. Nothing is rebased, so the pull requests above keep their base and their CI results.

Before the push it runs the test files both sides changed. While it waits for the next merge, it goes up the whole stack when
runners have nothing to do: it merges each pull request into the one above it and runs the CI there
(:mod:`scripts.pr_stack.ci_start`). After the merge the next one then holds the same files as before, so it needs no other CI
run. It also sends each pull request to the review panel that needs it, as soon as its first review is done, and names each one
of the stack whose report from the panel is there and waits for verdicts.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from scripts.pr_stack.checkout import Checkout, RealConflict, Update
from scripts.pr_stack.checks import PullRequestSnapshot, ci_result_counts
from scripts.pr_stack.ci_start import CiClient, CiRule, CiStarter
from scripts.pr_stack.findings import ReportWatch, ReviewFolder
from scripts.pr_stack.next_up import ReadyRule, merged_and_not_prepared, next_pull_requests
from scripts.pr_stack.panel import PanelRule, label_for_panel


class WrongStack(Exception):
    """The list of pull requests is not a stack that was merged into ``main`` step by step; going on would mix them up."""


class FollowClient(CiClient):
    """The access to GitHub, with the commit a merge created and the change of a pull request's base."""

    def merge_commit(self, pr_number: int) -> str:
        """Return the commit of ``main`` that merged a pull request."""
        out = self._run_checked(["gh", "pr", "view", str(pr_number), "--repo", self.repo, "--json", "mergeCommit"])
        return str(json.loads(out)["mergeCommit"]["oid"])

    def target_main(self, pr_number: int) -> None:
        """Let a pull request target ``main``."""
        self._run_checked(["gh", "api", "-X", "PATCH", f"repos/{self.repo}/pulls/{pr_number}", "-f", f"base={ReadyRule.MAIN}"])


class Follower:
    """Goes up a stack and prepares each pull request whose predecessor was merged."""

    #: GitHub shows the runners only to an administrator of the repository.
    NO_ADMINISTRATOR = "HTTP 403"
    #: So often in a row a step may fail while GitHub answers.
    MAXIMAL_FAILURES = 10
    #: While GitHub does not answer, the pause between two looks doubles up to this. It is the whole pause at once when GitHub
    #: refuses because of too many questions: who goes on asking then may be shut out.
    MAXIMAL_SECONDS_BETWEEN_LOOKS = 600.0
    #: Answers that waiting does not change: the login is refused, or there is no such pull request.
    LASTING_FAILURES = ("HTTP 401", "Could not resolve to a PullRequest")
    #: While waiting for a merge, the labels are looked at so often: a CI that ends makes a pull request ready.
    SECONDS_BETWEEN_LABELS = 30.0
    #: So often it looks whether the CI has room for another pull request; idle runners should not wait long.
    SECONDS_BETWEEN_CI_STARTS = 60.0
    #: So often it looks for finished reports of the review panel. A round of the panel takes an hour or two.
    SECONDS_BETWEEN_REPORTS = 300.0

    def __init__(self, client: FollowClient, checkout: Checkout, dry_run: bool, runs_tests: bool = True, maximal_branches: int = CiRule.MAXIMAL_BRANCHES) -> None:
        """Hold the access to GitHub and to git, whether to report only, whether to test a merge, and the limit of the CI."""
        self.client = client
        self.checkout = checkout
        self.dry_run = dry_run
        self.runs_tests = runs_tests
        self.ci_starter = CiStarter(client, checkout, maximal_branches, dry_run)
        self.starts_ci = True
        self.report_watch = ReportWatch(ReviewFolder(ReviewFolder.DEFAULT))
        #: The pull requests passed over at the last look, by reason; printed when they change.
        self._held: Dict[str, List[int]] = {}
        #: What a person has to settle, as reason and pull request; each is printed once, until a look finds it settled.
        self._problems: Set[Tuple[str, int]] = set()
        #: How each pull request looked when the panel's rule was last applied to it: its last commit, its target and its labels.
        self._seen_by_the_rule: Dict[int, Tuple[Any, ...]] = {}
        #: The pull requests this command prepares itself.
        self._followed: Set[int] = set()

    def prepare(self, merged: PullRequestSnapshot, following: PullRequestSnapshot) -> dict[str, Any]:
        """Bring the next pull request up to ``main`` and let it target ``main``.

        Args:
            merged: The pull request that was merged.
            following: The open pull request above it.

        Returns:
            What was done, in plain words; the key ``conflict`` lists files a person has to settle, the key
            ``failed_tests`` holds the output of tests that fail after the merge. In both cases nothing is pushed.

        Raises:
            WrongStack: If the first was not merged into ``main``, or the second was not built on it.
        """
        if following.head_ref == ReadyRule.MAIN:
            raise WrongStack(f"#{following.number} is a pull request from {ReadyRule.MAIN} itself; nothing is pushed there.")
        if merged.base_ref != ReadyRule.MAIN:
            raise WrongStack(f"#{merged.number} was merged into {merged.base_ref}, not into {ReadyRule.MAIN}.")
        if following.base_ref not in (ReadyRule.MAIN, merged.head_ref):  # GitHub itself lets it target main when it deletes the branch
            raise WrongStack(f"#{following.number} targets {following.base_ref}, not the branch of #{merged.number}; is one missing in the list?")
        report: dict[str, Any] = {"merged": merged.number, "next": following.number, "branch": following.head_ref}
        main = self.client.merge_commit(merged.number)
        self.checkout.git("fetch", "--quiet", "origin", ReadyRule.MAIN, following.head_ref, f"refs/pull/{merged.number}/head")
        between = self.checkout.commits_between(merged.head_sha, following.head_sha)
        merged_heads = {commit: number for number, commit in self.checkout.merged_since(between).items()}
        for commit in between:
            if commit in merged_heads:  # GitHub let the next one target main when it deleted that pull request's branch
                raise WrongStack(f"#{following.number} was built on #{merged_heads[commit]}, which is merged and missing in the list.")
        update: Optional[Update] = None
        if self.checkout.contains(following.head_sha, main):
            report["done"] = "it already holds the merge"
        elif self.checkout.contains(main, merged.head_sha):
            report["done"] = "nothing to update, it was not a squash merge"
        else:
            try:
                update = self.checkout.update(main, merged.head_sha, following.head_sha, merged.number, ci_result_counts(following))
            except RealConflict as conflict:
                return {**report, "conflict": str(conflict)}
            keeps = "the CI result before it counts" + (", but the Pants workflows run again" if update.pants_again else "")
            report["done"] = f"main merged in, {keeps if update.skips_ci else 'CI runs'}"
            report["files_main_brings_in"] = len(update.brought_in)
            report["changed_on_both_sides"] = list(update.changed_on_both_sides)
            if self.runs_tests and update.tests_changed_on_both_sides:
                may_be_pushed, outcome = self.checkout.test(update.commit, update.tests_changed_on_both_sides)
                if not may_be_pushed:
                    return {**report, "done": "nothing was pushed", "commit": update.commit, "failed_tests": outcome}
                report["tests_changed_on_both_sides"] = outcome
        if not self.dry_run:
            if update and (update.pants_again or not update.skips_ci) and ReadyRule.LABEL in following.labels:  # before the push: its CI has yet to succeed
                self.client.remove_label(following.number, ReadyRule.LABEL)
            if following.base_ref != ReadyRule.MAIN:  # first, so that the push starts the CI of a pull request to main
                self.client.target_main(following.number)
            if update:
                self.checkout.push(update.commit, following.head_ref, expected=following.head_sha)
                report["pushed"] = update.commit
        return report

    def step(self, numbers: Sequence[int]) -> Tuple[List[dict[str, Any]], int]:
        """Prepare the first open pull request of the stack if the one below it was merged.

        Args:
            numbers: The pull requests that are left, lowest first.

        Returns:
            What was done, and how many pull requests at the start of the list are settled.

        Raises:
            WrongStack: If one was closed without a merge, so that nobody knows what the next one should hold.
        """
        previous: Optional[PullRequestSnapshot] = None
        for position, number in enumerate(numbers):
            current = self.client.fetch_pr(number)
            if current.state == "CLOSED":
                raise WrongStack(f"#{number} was closed without a merge; take it off the list or restack what follows it.")
            if current.state != "MERGED":
                return ([self.prepare(previous, current)] if previous else []), position
            previous = current
        return [], len(numbers)

    def once(self, numbers: Sequence[int]) -> Tuple[int, int]:
        """Carry out one step, print what was done and keep the label ``ready to merge`` true.

        Returns:
            The exit code, 1 for a conflict or a failed test, and how many pull requests at the start of the list are settled.
        """
        reports, settled = self.step(numbers)
        for report in reports:
            print(json.dumps(report), flush=True)
            if "conflict" in report or "failed_tests" in report:
                return 1, settled
            if self.dry_run:
                continue
            if "pushed" in report and not self.client.shows(report["next"], report["pushed"]):
                print(json.dumps({"next": report["next"], "label": "left as it is, GitHub does not show the pushed commit yet"}), flush=True)
                continue
            print(json.dumps(next_pull_requests(self.client, self.checkout, dry_run=False)), flush=True)
        return 0, settled

    def start_next_ci(self) -> None:
        """Start the CI of the next pull request if there is room, and print what was started.

        When there is room and nothing to start, the reasons are printed, once until they change. Without the right to see
        the runners no CI is started, and the merges are still followed. A failed CI, a conflict and a run that did not start
        get a line of their own with ``needs_a_person``, for whoever watches the output.
        """
        if not self.starts_ci:
            return
        try:
            result = self.ci_starter.start_next()
        except RuntimeError as failure:
            if self.NO_ADMINISTRATOR not in str(failure) or self.client.TOO_MANY_QUESTIONS in str(failure):
                raise
            self.starts_ci = False
            print(json.dumps({"no_ci_starts": str(failure)}), flush=True)
            return
        if result["started"] is not None or (not result["no_room"] and result["held"] != self._held):
            print(json.dumps({"ci": result}), flush=True)
        prepares = {ReadyRule.NOT_PREPARED.format(number=number) for number in self._followed}
        problems = {
            (reason, number) for reason, numbers in result["held"].items() if CiRule.needs_a_person(reason) for number in numbers
            if not (number in self._followed and reason in prepares) and not self._may_pass(reason, number)
        }
        if not result["no_room"]:
            self._held = result["held"]
        for reason, number in sorted(problems - self._problems, key=lambda problem: problem[1]):
            print(json.dumps({"needs_a_person": number, "because": reason}), flush=True)
        looked_at = {number for numbers in result["held"].values() for number in numbers} | {result["started"]}
        self._problems = problems | {problem for problem in self._problems if problem[1] not in looked_at}

    def _may_pass(self, reason: str, number: int) -> bool:
        """Return whether a pull request lacks the one below it for the first time: GitHub needs a moment after a merge to let it target ``main``."""
        return reason.startswith(CiRule.BASE_WITHOUT_PULL_REQUEST) and number not in (self._held or {}).get(reason, [])

    def until_all_are_merged(self, numbers: Sequence[int], seconds_between_looks: float) -> int:
        """Carry out one step after each merge until every pull request of the list was merged.

        Between two merges the label ``ready to merge`` is kept true, and the CI of the pull requests above starts when
        there is room. An outage of the network or of GitHub is waited for, however long it takes. A step that fails
        although GitHub answers is repeated; when it fails ``MAXIMAL_FAILURES`` times in a row, the command ends.

        Returns:
            The exit code: 0 when all were merged, 1 at a conflict or a failed test.

        Raises:
            RuntimeError: If a step keeps failing, or GitHub gives an answer that waiting does not change.
        """
        left = list(numbers)
        self._followed = set(numbers)
        failures = 0
        pause = seconds_between_looks
        labels_are_due = ci_start_is_due = reports_are_due = time.monotonic()
        while left:
            try:
                state = self.client.fetch_pr(left[0]).state
            except RuntimeError as failure:
                if any(lasting in str(failure) for lasting in self.LASTING_FAILURES):
                    raise
                if self.client.TOO_MANY_QUESTIONS in str(failure):
                    pause = self.MAXIMAL_SECONDS_BETWEEN_LOOKS
                print(json.dumps({"no_answer": str(failure), "next_look_in_seconds": pause}), flush=True)
                time.sleep(pause)
                pause = min(2 * pause, self.MAXIMAL_SECONDS_BETWEEN_LOOKS)
                continue
            pause = seconds_between_looks
            try:
                if state != "OPEN":
                    exit_code, settled = self.once(left)
                    left = left[settled:]
                    if exit_code:
                        return exit_code
                else:
                    if time.monotonic() >= labels_are_due:
                        self.label_for_the_panel()
                        self.renew_labels()
                        labels_are_due = time.monotonic() + self.SECONDS_BETWEEN_LABELS
                    if time.monotonic() >= ci_start_is_due:
                        self.start_next_ci()
                        ci_start_is_due = time.monotonic() + self.SECONDS_BETWEEN_CI_STARTS
                    if time.monotonic() >= reports_are_due:
                        self.name_new_reports()
                        reports_are_due = time.monotonic() + self.SECONDS_BETWEEN_REPORTS
                failures = 0
            except RuntimeError as failure:
                if self.client.TOO_MANY_QUESTIONS in str(failure):
                    print(json.dumps({"no_answer": str(failure), "next_look_in_seconds": self.MAXIMAL_SECONDS_BETWEEN_LOOKS}), flush=True)
                    time.sleep(self.MAXIMAL_SECONDS_BETWEEN_LOOKS)
                    continue
                failures += 1
                if failures == self.MAXIMAL_FAILURES:
                    raise
                print(json.dumps({"trying_again_after": str(failure)}), flush=True)
            if left:
                time.sleep(seconds_between_looks)
        return 0

    def name_new_reports(self) -> None:
        """Print each pull request of the stack once when the review panel's report on it waits for verdicts."""
        in_the_stack = [item for item in self.client.open_pull_requests() if item.number in self._followed]
        for state in self.report_watch.new_reports(in_the_stack):
            print(json.dumps({"needs_a_person": state["pr"], "because": f"the review panel's report is there: {state['next']}"}), flush=True)

    def label_for_the_panel(self) -> None:
        """Send each open pull request to the review panel that needs it, as soon as its first review is done.

        The rule takes several questions to GitHub, so it is applied to a pull request only when its last commit, its target
        or its labels changed since the last look, or when a draft became ready. A question GitHub does not answer is repeated at the
        next look and holds up no other pull request. One that ``follow`` has yet to prepare after a merge waits: until then
        GitHub counts the merged changes as its own. Example: 20 lines on top of a merged pull request of 300 lines are shown
        as 320, which is no reason for the panel.
        """
        for item in self.client.open_pull_requests():
            state = (item.head_sha, item.base_ref, item.is_draft, frozenset(item.labels))
            if self._seen_by_the_rule.get(item.number) == state:
                continue
            try:
                if self._panel_rule_is_applied(item):
                    self._seen_by_the_rule[item.number] = state
            except RuntimeError as failure:
                if self.client.TOO_MANY_QUESTIONS in str(failure):
                    raise
                print(json.dumps({"no_answer_about": item.number, "because": str(failure)}), flush=True)

    def _panel_rule_is_applied(self, item: PullRequestSnapshot) -> bool:
        """Label one pull request if the rule asks for it; return ``False`` when ``follow`` has to prepare it first."""
        if not item.is_reviewed or item.is_draft or PanelRule.LABEL in item.labels:
            return True
        if item.base_ref == ReadyRule.MAIN:
            self.checkout.git("fetch", "--quiet", "origin", ReadyRule.MAIN, f"refs/pull/{item.number}/head")
            if merged_and_not_prepared(self.checkout, item.head_sha) is not None:
                return False
        result = label_for_panel(self.client, [item], self.dry_run)
        if result["labelled"]:
            print(json.dumps({"to_the_panel": result["labelled"]}), flush=True)
        return True

    def renew_labels(self) -> None:
        """Keep the label ``ready to merge`` true and print what can be merged, but only when a label changed."""
        result = next_pull_requests(self.client, self.checkout, self.dry_run, in_detail=False)
        if result["label_changes"]:
            print(json.dumps(result), flush=True)


def run(args: argparse.Namespace) -> int:
    """Carry out the command: once, or with ``--wait`` until every pull request of the list was merged."""
    if not args.skip_tests and importlib.util.find_spec("pytest") is None:
        raise SystemExit("This Python has no pytest, so no merge can be tested: start it with HiSim's environment, or give --skip-tests.")
    follower = Follower(FollowClient(repo=args.repo), Checkout(Path(__file__).resolve().parents[2]), args.dry_run, not args.skip_tests, args.max_branches)
    if args.wait:
        return follower.until_all_are_merged(args.prs, args.interval)
    return follower.once(args.prs)[0]


def add_command(commands: Any) -> None:
    """Add ``follow`` to the command line of ``python -m scripts.pr_stack``."""
    parser = commands.add_parser("follow", help="After a merge into main, prepare the next pull request of the stack.")
    parser.add_argument("--prs", type=int, nargs="+", required=True, metavar="N", help="The stack, lowest first, from the merged pull request up.")
    parser.add_argument("--wait", action="store_true", help="Keep going: wait for each merge and prepare the next one.")
    parser.add_argument("--interval", type=float, default=30.0, help="Seconds between two looks at GitHub while waiting (default: 30).")
    parser.add_argument("--max-branches", type=int, default=CiRule.MAXIMAL_BRANCHES, metavar="N",
                        help=f"Start no further CI while so many branches are in it (default: {CiRule.MAXIMAL_BRANCHES}).")
    parser.add_argument("--skip-tests", action="store_true", help="Push without running the test files both sides changed.")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be done; push nothing and change no base.")
    parser.set_defaults(run=run)
