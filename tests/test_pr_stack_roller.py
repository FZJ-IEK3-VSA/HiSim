"""Unit tests for ``scripts/pr_stack_roller.py``."""

from __future__ import annotations

import contextlib
import json
import subprocess
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import pytest

from scripts import pr_stack_roller as roller
from scripts.pr_stack.checks import CI_WORKFLOWS, PullRequestSnapshot, classify_pr, parse_pr_snapshot

pytestmark = pytest.mark.base


def _make_pr(
    number: int,
    head_ref: str,
    base_ref: str,
    *,
    state: str = "OPEN",
    is_draft: bool = False,
    labels: Sequence[str] = (),
    checks: Sequence[Mapping[str, Any]] = (),
    head_sha: str = "abc1234",
    mergeable: str = "MERGEABLE",
) -> PullRequestSnapshot:
    return parse_pr_snapshot(
        {
            "number": number,
            "headRefName": head_ref,
            "baseRefName": base_ref,
            "headRefOid": head_sha,
            "state": state,
            "isDraft": is_draft,
            "labels": [{"name": name} for name in labels],
            "statusCheckRollup": list(checks),
            "mergeable": mergeable,
        }
    )


def _check(
    name: str,
    *,
    workflow: str = "tests",
    status: str = "COMPLETED",
    conclusion: str = "SUCCESS",
    run_id: int = 1001,
    job_id: int = 2001,
) -> Dict[str, Any]:
    return {
        "name": name,
        "workflowName": workflow,
        "status": status,
        "conclusion": conclusion,
        "detailsUrl": f"https://github.com/FZJ-IEK3-VSA/HiSim/actions/runs/{run_id}/job/{job_id}",
    }


class FakeGitHubClient(roller.GitHubClient):
    """In-memory stub of :class:`roller.GitHubClient` for deterministic scheduling tests."""

    def __init__(
        self,
        prs: Mapping[int, PullRequestSnapshot],
        *,
        job_logs: Mapping[int, str] = (),  # type: ignore[assignment]
        latest_runs: Mapping[str, Dict[str, Any]] = (),  # type: ignore[assignment]
        bless_prs: Mapping[int, Dict[str, Any]] = (),  # type: ignore[assignment]
        run_failed_jobs_map: Mapping[int, List[Dict[str, Any]]] = (),  # type: ignore[assignment]
        pr_comments: Mapping[int, List[str]] = (),  # type: ignore[assignment]
    ) -> None:
        """Initialize the in-memory stub with fixture snapshots and logs."""
        super().__init__(runner=lambda _cmd: subprocess.CompletedProcess([], 0, "", ""))
        self.prs: Dict[int, PullRequestSnapshot] = dict(prs)
        self.job_logs: Dict[int, str] = dict(job_logs)
        self.latest_runs: Dict[str, Dict[str, Any]] = dict(latest_runs)
        self.bless_prs: Dict[int, Dict[str, Any]] = dict(bless_prs)
        self.run_failed_jobs_map: Dict[int, List[Dict[str, Any]]] = dict(run_failed_jobs_map)
        self.pr_comments: Dict[int, List[str]] = dict(pr_comments)
        self.unreadable_comments: Set[int] = set()
        self.comment_requests: List[int] = []
        self.added_labels: List[Tuple[int, str]] = []
        self.removed_labels: List[Tuple[int, str]] = []
        self.marked_ready: List[int] = []
        self.reruns: List[int] = []
        self.dispatched_blesses: List[Tuple[str, bool]] = []
        self.unfinished: Dict[str, int] = {}
        self.asked_about: List[str] = []

    def unfinished_runs(self, head_sha: str) -> Dict[str, int]:
        """Return the canned unfinished runs, the same for every commit."""
        self.asked_about.append(head_sha)
        return self.unfinished

    def fetch_pr(self, pr_number: int) -> PullRequestSnapshot:
        """Return the canned pull-request snapshot."""
        return self.prs[pr_number]

    def pr_comment_bodies(self, pr_number: int) -> List[str]:
        """Return canned issue comment bodies for ``pr_number``, or fail as ``gh`` would."""
        self.comment_requests.append(pr_number)
        if pr_number in self.unreadable_comments:
            raise RuntimeError("Command failed (1): gh api\nconnection reset")
        return list(self.pr_comments.get(pr_number, ()))

    def add_label(self, pr_number: int, label: str = roller.RUN_CI_LABEL) -> None:
        """Record a label addition."""
        self.added_labels.append((pr_number, label))

    def remove_label(self, pr_number: int, label: str = roller.RUN_CI_LABEL) -> None:
        """Record a label removal."""
        self.removed_labels.append((pr_number, label))

    def mark_ready(self, pr_number: int) -> None:
        """Record a ready-for-review transition."""
        self.marked_ready.append(pr_number)

    def job_log(self, job_id: int) -> str:
        """Return the canned log text for a job."""
        return self.job_logs.get(job_id, "")

    def rerun_failed_jobs(self, run_id: int) -> None:
        """Record an automatic failed-job rerun."""
        self.reruns.append(run_id)

    def dispatch_golden_update(self, branch: str, reason: str, force_rewrite: bool) -> None:
        """Record a golden-update workflow dispatch."""
        _ = reason
        self.dispatched_blesses.append((branch, force_rewrite))

    def latest_workflow_run(self, workflow: str, branch: str) -> Dict[str, Any] | None:
        """Return the canned latest workflow run for a branch."""
        _ = workflow
        return self.latest_runs.get(branch)

    def find_bless_pr(self, run_id: int) -> Dict[str, Any] | None:
        """Return the canned bless PR opened for a run."""
        return self.bless_prs.get(run_id)

    def run_failed_jobs(self, run_id: int) -> List[Dict[str, Any]]:
        """Return canned failed jobs for a workflow run."""
        return self.run_failed_jobs_map.get(run_id, [])


def test_order_stack_sorts_parent_before_child_regardless_of_pr_number() -> None:
    """Topological ordering puts base PRs before dependent stacked PRs."""
    pr_top = _make_pr(1480, "bot/top", "bot/mid")
    pr_root = _make_pr(1490, "bot/root", "main")
    pr_mid = _make_pr(1485, "bot/mid", "bot/root")
    ordered = roller.order_stack([pr_top, pr_root, pr_mid])
    assert [p.number for p in ordered] == [1490, 1485, 1480]


def test_classify_pr_treats_all_skipped_unlabeled_stacked_pr_as_idle() -> None:
    """An unlabeled stacked PR whose gate jobs were skipped is IDLE, not GREEN."""
    pr = _make_pr(
        1486,
        "bot/child",
        "bot/parent",
        checks=[_check("detect changed paths", conclusion="SKIPPED")],
    )
    assert classify_pr(pr).phase == "IDLE"


def test_roll_once_respects_max_slots_and_uses_run_ci_label() -> None:
    """With 3 idle PRs and max_slots=2, only the bottom 2 PRs receive ``run-ci``."""
    client = FakeGitHubClient(
        {
            1: _make_pr(1, "bot/a", "main"),
            2: _make_pr(2, "bot/b", "bot/a", is_draft=True),
            3: _make_pr(3, "bot/c", "bot/b"),
        }
    )
    config = roller.RollerConfig(pr_numbers=(3, 1, 2), max_slots=2)
    code, payload, _actions = roller.roll_once(client, config, {}, {})
    assert code is None
    assert payload["event"] == "IN_PROGRESS"
    assert client.added_labels == [(1, "run-ci"), (2, "run-ci")]
    assert client.marked_ready == [2]


def test_a_conflicting_pull_request_takes_no_slot() -> None:
    """Catches the stack standing still: GitHub starts no CI for a pull request that conflicts with its base."""
    client = FakeGitHubClient(
        {
            1: _make_pr(1, "a", "main", mergeable="CONFLICTING", labels=["run-ci"]),
            2: _make_pr(2, "b", "main"),
        }
    )
    config = roller.RollerConfig(pr_numbers=(1, 2), max_slots=1)

    code, _payload, actions = roller.roll_once(client, config, {}, {}, {1: "abc1234"})

    assert code is None and client.added_labels == [(2, "run-ci")]
    assert actions[0] == "Passed over #1 (a): it conflicts with main"

    client.prs[2] = _make_pr(2, "b", "main", checks=[_check("pytest (base)")])
    code, payload, _actions = roller.roll_once(client, config, {}, {}, {1: "abc1234"})
    assert code == roller.EXIT_REAL_FAILURE and payload == {"event": "REAL_FAILURE", "kind": "conflict", "prs": [1]}


def test_roll_once_auto_retries_known_infra_flake_once_then_escalates() -> None:
    """Transient DNS/LPG/Podman flakes rerun silently once, then report REAL_FAILURE on repeat."""
    pr_failed = _make_pr(
        1485,
        "bot/a",
        "main",
        labels=("run-ci",),
        checks=[_check("golden-year year-1", conclusion="FAILURE", run_id=505, job_id=9001)],
    )
    client = FakeGitHubClient(
        {1485: pr_failed},
        job_logs={9001: "Error: getaddrinfo EAI_AGAIN cache.example.com"},
    )
    config = roller.RollerConfig(pr_numbers=(1485,), max_flake_retries=1)
    retries: Dict[Tuple[int, int], int] = {}

    code1, _payload1, actions1 = roller.roll_once(client, config, retries, {})
    assert code1 is None
    assert client.reruns == [505]
    assert any("EAI_AGAIN" in a for a in actions1)

    code2, payload2, _actions2 = roller.roll_once(client, config, retries, {})
    assert code2 == roller.EXIT_REAL_FAILURE
    assert payload2["event"] == "REAL_FAILURE"
    assert payload2["pr"] == 1485
    assert client.reruns == [505]


def test_roll_once_reports_real_test_failure_immediately_with_log_tail() -> None:
    """Real assertion failures do not retry and wake the agent with the assertion snippet."""
    pr_failed = _make_pr(
        1493,
        "bot/battery",
        "bot/prev",
        labels=("run-ci",),
        checks=[_check("pytest (base)", conclusion="FAILURE", run_id=606, job_id=9002)],
    )
    pr_running = _make_pr(
        1492,
        "bot/prev",
        "main",
        labels=("run-ci",),
        checks=[_check("pytest (base)", status="IN_PROGRESS", conclusion="")],
    )
    client = FakeGitHubClient(
        {1492: pr_running, 1493: pr_failed},
        job_logs={9002: "line1\nFAILED test_foo.py::test_bar\nAssertionError: 25.75 <= 15.8\n"},
    )
    config = roller.RollerConfig(pr_numbers=(1492, 1493))
    code, payload, _ = roller.roll_once(client, config, {}, {})
    assert code == roller.EXIT_REAL_FAILURE
    assert payload["pr"] == 1493
    assert payload["other_active_prs"] == [1492]
    assert "AssertionError: 25.75 <= 15.8" in payload["failures"][0]["log_tail"]
    assert not client.reruns


@pytest.mark.parametrize(
    ("checks", "unfinished", "stops"),
    [
        ([_check("summary", conclusion="FAILURE", run_id=5)], {"tests": 6}, False),
        ([_check("summary", conclusion="FAILURE", run_id=5)], {"tests": 5}, True),
        ([_check("summary", conclusion="FAILURE", run_id=5)], {"quality": 6}, True),
        ([_check("a", conclusion="FAILURE", run_id=5), _check("b", workflow="quality", conclusion="FAILURE", run_id=5)], {"tests": 6}, True),
        ([], {"tests": 6}, False),
        ([_check("a", conclusion="CANCELLED", run_id=5)], {"tests": 6}, False),
        ([_check("a"), _check("b", workflow="golden-check")], {"quality": 6}, False),
    ],
    ids=["replaced", "its own run goes on", "another workflow", "one of two replaced", "no checks yet", "cancelled for a newer one",
         "one workflow still waits"],
)
def test_a_result_about_to_be_replaced_does_not_count(checks: List[Any], unfinished: Dict[str, int], stops: bool) -> None:
    """Catches the roller stopping at a run GitHub cancelled for a newer one, or starting the CI a push has started already."""
    client = FakeGitHubClient({7: _make_pr(7, "a", "main", labels=("run-ci",), checks=checks)})
    client.unfinished = unfinished

    code, _, _ = roller.roll_once(client, roller.RollerConfig(pr_numbers=(7,)), {}, {})

    assert code == (roller.EXIT_REAL_FAILURE if stops else None)
    assert not client.added_labels


def test_a_workflow_that_never_ran_is_no_success() -> None:
    """Catches "all green" on a pull request without any result of the linters, for example because GitHub could not start them."""
    checks = [_check("a"), _check("b", workflow="golden-check")]
    client = FakeGitHubClient({7: _make_pr(7, "a", "main", labels=("run-ci",), checks=checks)})

    code, payload, _ = roller.roll_once(client, roller.RollerConfig(pr_numbers=(7,)), {}, {})

    assert code == roller.EXIT_REAL_FAILURE and payload["without_success"] == {7: ["quality"]}


def test_a_ci_a_push_has_started_takes_a_slot() -> None:
    """Catches more pull requests in the CI than allowed when the runs of one show no checks yet."""
    client = FakeGitHubClient({7: _make_pr(7, "a", "main"), 8: _make_pr(8, "b", "a")})
    client.unfinished = {"tests": 6}

    roller.roll_once(client, roller.RollerConfig(pr_numbers=(7, 8), max_slots=1), {}, {})
    assert not client.added_labels and client.asked_about == ["abc1234"]


def test_a_conflict_does_not_end_the_round_of_another_pull_request() -> None:
    """Catches the roller stopping at a conflict although it still has to read the comments of another pull request again."""
    client = FakeGitHubClient({
        7: _make_pr(7, "a", "main", mergeable="CONFLICTING"), 8: _make_pr(8, "b", "main", labels=(roller.LOCALREVIEW_READY_LABEL,)),
    })
    client.unreadable_comments = {8}

    code, _, _ = roller.roll_once(client, roller.RollerConfig(pr_numbers=(7, 8), require_localreview=True), {}, {})

    assert code is None


def test_unfinished_runs_names_the_newest_of_each_workflow() -> None:
    """Catches a finished run, or an older one, being taken for the one to wait for."""
    runs = [("tests", 5, "in_progress"), ("tests", 6, "pending"), ("quality", 7, "completed")]
    answer = json.dumps([{"workflowName": name, "databaseId": number, "status": status} for name, number, status in runs])
    client = roller.GitHubClient(runner=lambda cmd: subprocess.CompletedProcess(list(cmd), 0, answer, ""))

    assert client.unfinished_runs("abc") == {"tests": 6}


def test_roll_once_dispatches_golden_update_and_emits_bless_ready() -> None:
    """A PR marked ``--bless`` dispatches ``golden-update.yml`` first and wakes on ``BLESS_READY``."""
    pr = _make_pr(1493, "bot/battery", "bot/prev", head_sha="deadbeef")
    client = FakeGitHubClient(
        {1493: pr},
        latest_runs={
            "bot/battery": {
                "databaseId": 7777,
                "status": "completed",
                "conclusion": "success",
                "headSha": "deadbeef",
                "url": "https://github.com/FZJ-IEK3-VSA/HiSim/actions/runs/7777",
            }
        },
        bless_prs={7777: {"number": 1501, "url": "https://github.com/FZJ-IEK3-VSA/HiSim/pull/1501"}},
    )
    config = roller.RollerConfig(pr_numbers=(1493,), bless_prs=frozenset({1493}))
    blessing: Dict[int, str] = {}

    code1, _payload1, _ = roller.roll_once(client, config, {}, blessing)
    assert code1 is None
    assert client.dispatched_blesses == [("bot/battery", False)]
    assert not client.added_labels

    code2, payload2, _ = roller.roll_once(client, config, {}, blessing)
    assert code2 == roller.EXIT_BLESS_READY
    assert payload2["event"] == "BLESS_READY"
    assert payload2["bless_pr"] == 1501
    assert payload2["bless_branch"] == "bless/golden-7777"


def test_roll_once_returns_all_green_when_stack_complete() -> None:
    """Returns exit code 0 with ALL_GREEN once every PR is GREEN or MERGED."""
    client = FakeGitHubClient(
        {
            1491: _make_pr(1491, "bot/a", "main", state="MERGED"),
            1492: _make_pr(1492, "bot/b", "main", checks=[_check(name, workflow=name) for name in CI_WORKFLOWS]),
        }
    )
    code, payload, _ = roller.roll_once(client, roller.RollerConfig(pr_numbers=(1491, 1492)), {}, {})
    assert code == roller.EXIT_ALL_GREEN
    assert payload["event"] == "ALL_GREEN"


def test_cmd_status_outputs_valid_json(capsys: pytest.CaptureFixture[str]) -> None:
    """``status`` prints machine-readable JSON ordered bottom-up."""
    client = FakeGitHubClient(
        {
            1492: _make_pr(1492, "bot/a", "main", checks=[_check("pytest (base)")]),
            1493: _make_pr(1493, "bot/b", "bot/a"),
        }
    )
    rc = roller.cmd_status(client, [1493, 1492])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["event"] == "STATUS"
    assert [row["pr"] for row in data["stack"]] == [1492, 1493]
    assert [row["phase"] for row in data["stack"]] == ["GREEN", "IDLE"]


def test_classify_pr_ignores_unexpanded_matrix_ghost_cancelled_check() -> None:
    """Stale unexpanded ``${{ ... }}`` cancelled matrix placeholders do not block GREEN."""
    pr = _make_pr(
        1497,
        "bot/a",
        "main",
        labels=("run-ci",),
        checks=[
            _check("golden week-1", workflow="golden-check", conclusion="SUCCESS", run_id=2002),
            _check("golden ${{ matrix.horizon }}", workflow="golden-check", conclusion="CANCELLED", run_id=1001),
        ],
    )
    ev = classify_pr(pr)
    assert ev.phase == "GREEN"
    assert not ev.cancelled_checks


def test_classify_pr_ignores_superseded_cancelled_run_in_same_workflow() -> None:
    """A cancelled check from an older run_id is ignored once a newer run in the same workflow succeeds."""
    pr = _make_pr(
        1497,
        "bot/a",
        "main",
        labels=("run-ci",),
        checks=[
            _check("pytest (base)", workflow="tests", conclusion="SUCCESS", run_id=2005),
            _check("pytest (old-shard)", workflow="tests", conclusion="CANCELLED", run_id=1999),
        ],
    )
    assert classify_pr(pr).phase == "GREEN"


def test_classify_pr_ghost_cancelled_without_passes_is_idle_not_green() -> None:
    """A PR with only ghost-cancelled or skipped checks and zero passes stays IDLE."""
    pr = _make_pr(
        1498,
        "bot/b",
        "bot/a",
        checks=[
            _check("golden ${{ matrix.horizon }}", workflow="golden-check", conclusion="CANCELLED", run_id=1001),
            _check("detect changed paths", workflow="tests", conclusion="SKIPPED", run_id=1002),
        ],
    )
    assert classify_pr(pr).phase == "IDLE"


@pytest.mark.parametrize(
    ("checks", "phase"),
    [
        ([_check("a", conclusion="FAILURE", run_id=1), _check("a", run_id=2)], "GREEN"),
        ([_check("a", run_id=1), _check("a", conclusion="FAILURE", run_id=2)], "FAILED"),
        ([_check("a", run_id=1), _check("a", conclusion="CANCELLED", run_id=2)], "GREEN"),
        ([_check("Dependabot", workflow="/.github/dependabot.yml", run_id=1), _check("a", conclusion="SKIPPED", run_id=2)], "IDLE"),
        ([_check("a", run_id=1), _check("last nightly", workflow="nightly-status", conclusion="FAILURE", run_id=2)], "GREEN"),
    ],
    ids=["failed then green", "green then failed", "green then a cancelled no-op", "only GitHub's own check", "nightly failed"],
)
def test_only_the_newest_ci_run_counts(checks: List[Any], phase: str) -> None:
    """Catches an outdated failure stopping the stack, and a pull request without CI being passed over as green."""
    assert classify_pr(_make_pr(1, "a", "main", checks=checks)).phase == phase


def test_roll_once_never_retriggers_same_sha_twice_on_webhook_lag_or_repeat_cancel() -> None:
    """Loop-breaker reserves slot on IDLE lag and escalates instead of looping on repeat CANCELLED."""
    pr_idle = _make_pr(1497, "bot/a", "main", head_sha="sha1")
    client = FakeGitHubClient({1497: pr_idle})
    config = roller.RollerConfig(pr_numbers=(1497,), max_slots=2)
    triggered: Dict[int, str] = {}

    # Tick 1: IDLE -> triggers CI once and records sha1.
    code1, _payload1, _ = roller.roll_once(client, config, {}, {}, triggered)
    assert code1 is None
    assert client.added_labels == [(1497, "run-ci")]
    assert triggered == {1497: "sha1"}

    # Tick 2: still IDLE (GitHub webhook lag) -> stays RUNNING, does NOT re-trigger.
    code2, payload2, _ = roller.roll_once(client, config, {}, {}, triggered)
    assert code2 is None
    assert payload2["stack"][0]["phase"] == "RUNNING"
    assert client.added_labels == [(1497, "run-ci")]

    # Tick 3: ends up genuinely CANCELLED on the same sha1 -> escalates instead of looping.
    client.prs[1497] = _make_pr(
        1497,
        "bot/a",
        "main",
        head_sha="sha1",
        labels=("run-ci",),
        checks=[_check("pytest (base)", workflow="tests", conclusion="CANCELLED", run_id=3001)],
    )
    code3, payload3, _ = roller.roll_once(client, config, {}, {}, triggered)
    assert code3 == roller.EXIT_REAL_FAILURE
    assert payload3["kind"] == "pr-ci-cancelled"
    assert client.added_labels == [(1497, "run-ci")]


def test_roll_once_require_localreview_enforces_label_and_matching_head_sha() -> None:
    """With ``require_localreview=True``, only PRs with ``localreview-ready`` and matching SHA trigger CI."""
    pr_unreviewed = _make_pr(1601, "bot/a", "main", head_sha="sha_a1")
    pr_stale_sha = _make_pr(
        1602,
        "bot/b",
        "bot/a",
        head_sha="sha_b2",
        labels=(roller.LOCALREVIEW_READY_LABEL,),
    )
    pr_finalfail = _make_pr(
        1603,
        "bot/c",
        "bot/b",
        head_sha="sha_c1",
        labels=(roller.LOCALREVIEW_READY_LABEL, roller.LOCALREVIEW_FINALFAIL_LABEL),
    )
    pr_ready = _make_pr(
        1604,
        "bot/d",
        "bot/c",
        head_sha="sha_d1",
        labels=(roller.LOCALREVIEW_READY_LABEL,),
    )
    client = FakeGitHubClient(
        {1601: pr_unreviewed, 1602: pr_stale_sha, 1603: pr_finalfail, 1604: pr_ready},
        pr_comments={
            1602: ["<!-- localreview: sha=sha_b1 verdict=ready tier=2 -->\nOld review."],
            1603: ["<!-- localreview: sha=sha_c1 verdict=ready tier=2 -->\nConflicting label."],
            1604: ["<!-- localreview: sha=sha_d1 verdict=ready tier=2 -->\nPassed."],
        },
    )
    config = roller.RollerConfig(
        pr_numbers=(1601, 1602, 1603, 1604),
        max_slots=4,
        require_localreview=True,
    )
    code, payload, _ = roller.roll_once(client, config, {}, {})
    assert code is None
    assert client.added_labels == [(1604, "run-ci")]
    phases = {row["pr"]: row["phase"] for row in payload["stack"]}
    assert phases == {
        1601: "AWAITING_LOCALREVIEW",
        1602: "AWAITING_LOCALREVIEW",
        1603: "AWAITING_LOCALREVIEW",
        1604: "RUNNING",
    }
    # Comments are read once per round, and only for PRs that carry the ready label.
    assert client.comment_requests == [1602, 1603, 1604]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Review\n<!-- localreview: sha=abc verdict=ready tier=2 -->\nPassed.",
            {"sha": "abc", "verdict": "ready", "tier": "2"},
        ),
        ("<!--localreview: sha=abc noise-->", {"sha": "abc"}),
        ("<!-- localreview: noise -->", None),
        ("sha=abc verdict=ready", None),
        ("", None),
    ],
)
def test_parse_localreview_marker(text: str, expected: Optional[Dict[str, str]]) -> None:
    """Only ``key=value`` fields inside a marker count; without any the result is ``None``."""
    assert roller.parse_localreview_marker(text) == expected


@pytest.mark.parametrize(
    ("labels", "verdicts", "expected"),
    [
        (("localreview-ready",), ("sha1 ready",), True),
        ((), ("sha1 ready",), False),
        (("localreview-ready", "localreview-finalfail"), ("sha1 ready",), False),
        (("localreview-ready",), (), False),
        (("localreview-ready",), ("sha0 ready",), False),
        (("localreview-ready",), ("sha1 ready", "sha1 changes"), False),
        (("localreview-ready",), ("sha1 changes", "sha1 ready"), True),
        (("localreview-ready",), ("sha1 ready", "sha0 changes"), True),
    ],
)
def test_is_localreview_ready_follows_the_newest_verdict_for_the_head(
    labels: Sequence[str], verdicts: Sequence[str], expected: bool
) -> None:
    """A withdrawn sign-off, a sign-off of another commit or a missing label must not start CI."""
    pr = _make_pr(1601, "bot/a", "main", head_sha="sha1", labels=labels)
    comments = ["A comment without a marker."]
    for entry in verdicts:
        sha, verdict = entry.split()
        comments.append(f"<!-- localreview: sha={sha} verdict={verdict} -->")
    assert roller.is_localreview_ready(pr, comments) is expected


@pytest.mark.parametrize("marker_sha", ["sha1", ""])
def test_is_localreview_ready_refuses_an_unknown_head_commit(marker_sha: str) -> None:
    """Without a head commit no sign-off can be matched, not even one with an empty ``sha``."""
    pr = _make_pr(1601, "bot/a", "main", head_sha="", labels=(roller.LOCALREVIEW_READY_LABEL,))
    assert not roller.is_localreview_ready(pr, [f"<!-- localreview: sha={marker_sha} verdict=ready -->"])


def test_pr_comment_bodies_reads_all_pages_in_order() -> None:
    """The newest comments are on the last page, so reading only the first page misses the latest sign-off."""
    bodies = ["first\nsecond line", "", "line separator \u2028 inside", "<!-- localreview: sha=a verdict=ready -->"]
    commands: List[Sequence[str]] = []

    def run(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """Answer as ``gh`` does with ``--jq ... tojson``: one JSON string per line."""
        commands.append(cmd)
        out = "".join(json.dumps(body, ensure_ascii=False) + "\n" for body in bodies)
        return subprocess.CompletedProcess(cmd, 0, out, "")

    assert roller.GitHubClient(runner=run).pr_comment_bodies(1601) == bodies
    assert len(commands) == 1
    assert "--paginate" in commands[0]


def test_pr_comment_bodies_of_a_pr_without_comments_is_empty() -> None:
    """``gh`` prints nothing for a PR without comments, which is no error."""
    client = roller.GitHubClient(runner=lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""))
    assert not client.pr_comment_bodies(1601)


def test_pr_comment_bodies_raises_when_gh_fails() -> None:
    """A failed request must not look like a PR without comments."""
    client = roller.GitHubClient(runner=lambda cmd: subprocess.CompletedProcess(cmd, 1, "", "HTTP 502"))
    with pytest.raises(RuntimeError, match="HTTP 502"):
        client.pr_comment_bodies(1601)


def test_roll_once_reports_unreadable_comments_and_tries_again_next_round() -> None:
    """A failed comment request is shown and holds back only its own PR, and only until it succeeds."""
    labels = (roller.LOCALREVIEW_READY_LABEL,)
    client = FakeGitHubClient(
        {
            1601: _make_pr(1601, "bot/a", "main", head_sha="sha_a", labels=labels),
            1602: _make_pr(1602, "bot/b", "bot/a", head_sha="sha_b", labels=labels),
        },
        pr_comments={
            1601: ["<!-- localreview: sha=sha_a verdict=ready -->"],
            1602: ["<!-- localreview: sha=sha_b verdict=ready -->"],
        },
    )
    client.unreadable_comments = {1601}
    config = roller.RollerConfig(pr_numbers=(1601, 1602), require_localreview=True)
    triggered: Dict[int, str] = {}

    code, _payload, actions = roller.roll_once(client, config, {}, {}, triggered)
    assert code is None
    assert client.added_labels == [(1602, "run-ci")]
    assert any("#1601" in action and "connection reset" in action for action in actions)

    client.unreadable_comments = set()
    code, _payload, _ = roller.roll_once(client, config, {}, {}, triggered)
    assert code is None
    assert client.added_labels == [(1602, "run-ci"), (1601, "run-ci")]


def test_roll_once_stack_awaiting_localreview_is_not_all_green() -> None:
    """A stack of green PRs and one unreviewed PR is still in progress, and says each round what it waits for."""
    client = FakeGitHubClient(
        {
            1601: _make_pr(1601, "bot/a", "main", checks=[_check("pytest (base)")]),
            1602: _make_pr(1602, "bot/b", "bot/a", head_sha="sha_b"),
        }
    )
    config = roller.RollerConfig(pr_numbers=(1601, 1602), require_localreview=True)
    for _ in range(2):
        code, payload, actions = roller.roll_once(client, config, {}, {})
        assert code is None
        assert payload["event"] == "IN_PROGRESS"
        assert len(actions) == 1 and "#1602" in actions[0]


@pytest.mark.parametrize(("answer", "fails"), [("gh: Label does not exist (HTTP 404)", False), ("error connecting to api.github.com", True)])
def test_a_label_that_could_not_be_removed_is_reported(answer: str, fails: bool) -> None:
    """Catches a label called removed that is still there, because the network failed."""
    client = roller.GitHubClient(runner=lambda cmd: subprocess.CompletedProcess(list(cmd), 1, "", answer))

    with pytest.raises(RuntimeError, match="Could not remove label 'run-ci' from #7") if fails else contextlib.nullcontext():
        client.remove_label(7)


def test_a_command_that_stalls_counts_as_failed() -> None:
    """Catches a connection that stalls without an error holding up the wait for good."""
    done = roller._default_runner(["sleep", "5"], seconds=0.05)  # pylint: disable=protected-access

    assert (done.returncode, done.stderr) == (124, "no answer within 0.05 s")
