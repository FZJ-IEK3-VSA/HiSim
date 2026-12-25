"""Tests of the merges ``scripts/pr_stack`` makes when both sides changed the page a program writes."""

import subprocess
from pathlib import Path

import pytest

from scripts.pr_stack.checkout import Checkout, RealConflict
from tests.pr_stack_repository import Stack, look_once, ready_to_test

pytestmark = pytest.mark.base


class PageStack(Stack):
    """A stack whose page ``translation_map.html`` holds the files ``notes`` and ``roofs`` in one line, as a program writes it.

    Pull request 1 changes ``notes`` and pull request 2 ``roofs``, so git merges both files but not the page.
    """

    PROGRAM = "hisim/renovisor/__main__.py"
    WRITES = (
        "from pathlib import Path; "
        "Path('roadmap/renovisor/translation_map.html').write_text(' '.join(Path(name).read_text().split()[0] for name in ('notes', 'roofs')) + '\\n')"
    )

    def __init__(self, folder: Path, program: str = WRITES) -> None:
        """Create the stack; every branch holds the program."""
        super().__init__(folder)
        self.git("switch", "-q", "main")
        self.write({"hisim/__init__.py": "", "hisim/renovisor/__init__.py": "", self.PROGRAM: program, "notes": "old", "roofs": "old",
                    Checkout.GENERATED_PAGE: "old old\n"})
        for number in self.pull_requests:
            self.git("switch", "-q", f"branch-{number}")
            self.git("merge", "-q", "--no-edit", "main")
            self.git("push", "-q", "origin", f"branch-{number}")
        self.git("switch", "-q", "branch-1")
        self.write({"notes": "new", Checkout.GENERATED_PAGE: "new old\n"})
        self.git("switch", "-q", "branch-2")
        self.write({"roofs": "slate", Checkout.GENERATED_PAGE: "old slate\n"})

    def write(self, files: dict[str, str]) -> None:
        """Write files on the present branch and push them."""
        for name, text in files.items():
            path = self.clone / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.git("add", *files)
        self.git("commit", "-q", "-m", "change")
        self.git("push", "-q", "origin", "HEAD")

    def merge_below(self, checkout: Checkout) -> str:
        """Merge pull request 1 into pull request 2 and return the page the merge holds."""
        update = checkout.merge_below(self.head(1), self.head(2), 1, keeps_ci=True)
        assert update is not None and not update.skips_ci, "nobody has tested the two together"
        return self.git("show", f"{update.commit}:{Checkout.GENERATED_PAGE}")


def test_a_page_both_changed_is_written_anew(tmp_path: Path) -> None:
    """Neither side's page is right: the merged one holds both changes. No checkout is left behind."""
    stack = PageStack(tmp_path)
    assert stack.merge_below(Checkout(stack.clone)) == "new slate"
    assert len(stack.git("worktree", "list").splitlines()) == 1


def test_the_page_is_written_once_for_the_same_merge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``follow`` meets the merge at each look, and writing the page takes a minute."""
    stack = PageStack(tmp_path)
    checkout = Checkout(stack.clone)
    page = stack.merge_below(checkout)
    monkeypatch.setattr(Checkout, "_run_python", staticmethod(lambda *arguments: pytest.fail("written a second time")))
    assert stack.merge_below(checkout) == page


@pytest.mark.parametrize("its_ci_succeeded", [True, False])
def test_the_ci_starts_on_the_page_written_anew(tmp_path: Path, its_ci_succeeded: bool) -> None:
    """GitHub calls it a conflict, but it wakes nobody, and the CI sees the page before anybody merges it."""
    stack = PageStack(tmp_path)
    ready_to_test(stack, 1, 2)
    stack.pull_requests[2]["mergeable"] = "CONFLICTING"
    if not its_ci_succeeded:
        stack.pull_requests[2]["statusCheckRollup"] = []
    result = look_once(stack)
    assert (result["started"], result["merged_in"], result["workflows"]) == (2, 1, [])
    assert stack.git("show", f"{stack.head(2)}:{Checkout.GENERATED_PAGE}") == "new slate"


def test_after_a_merge_into_main_the_page_is_written_anew(tmp_path: Path) -> None:
    """``main`` got another note after the pull request below was built, so the next one conflicts with ``main`` in the page."""
    stack = PageStack(tmp_path)
    stack.merge()
    report = stack.follow()
    assert "conflict" not in report and report["done"] == "main merged in, CI runs"
    assert stack.git("show", f"{stack.head(2)}:{Checkout.GENERATED_PAGE}") == "new slate"


def test_another_file_in_conflict_is_left_to_a_person(tmp_path: Path) -> None:
    """The page follows from the other files, so it can be written only when those are settled."""
    stack = PageStack(tmp_path)
    stack.git("switch", "-q", "branch-2")
    stack.write({"notes": "different"})
    with pytest.raises(RealConflict, match=f"^notes, {Checkout.GENERATED_PAGE}$"):
        stack.merge_below(Checkout(stack.clone))


def test_a_page_one_side_deleted_is_left_to_a_person(tmp_path: Path) -> None:
    """Whoever deletes the page has a reason, so it does not come back unseen."""
    stack = PageStack(tmp_path)
    stack.git("switch", "-q", "branch-2")
    stack.git("rm", "-q", Checkout.GENERATED_PAGE)
    stack.git("commit", "-q", "-m", "no page")
    stack.git("push", "-q", "origin", "HEAD")
    with pytest.raises(RealConflict, match=f"^{Checkout.GENERATED_PAGE}$"):
        stack.merge_below(Checkout(stack.clone))


def test_a_program_stopped_from_outside_is_started_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Memory that ran out at one look is free at the next, so that failure is not remembered."""
    stack = PageStack(tmp_path)
    checkout = Checkout(stack.clone)
    with monkeypatch.context() as short_of_memory:
        short_of_memory.setattr(Checkout, "_run_python", staticmethod(lambda *arguments: subprocess.CompletedProcess([], -9, "", "")))
        with pytest.raises(RealConflict, match="stopped by signal 9"):
            stack.merge_below(checkout)
    assert stack.merge_below(checkout) == "new slate"


@pytest.mark.parametrize(
    ("program", "seconds", "reason"),
    [("raise ValueError('no such note')", 60.0, "cannot be written anew: ValueError: no such note"),
     ("pass", 60.0, "cannot be written anew: the program wrote no page"),
     ("import time; time.sleep(60)", 0.5, "was not written anew within 0.5 s")],
    ids=["it fails", "it writes nothing", "it hangs"],
)
def test_a_page_that_cannot_be_written_is_left_to_a_person(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: str, seconds: float, reason: str
) -> None:
    """The merged program may be broken although git saw no conflict in it. The second look says the same."""
    monkeypatch.setattr(Checkout, "SECONDS_FOR_THE_PAGE", seconds)
    stack = PageStack(tmp_path, program)
    checkout = Checkout(stack.clone)
    for _look in range(2):
        with pytest.raises(RealConflict, match=reason):
            stack.merge_below(checkout)
    assert len(stack.git("worktree", "list").splitlines()) == 1
