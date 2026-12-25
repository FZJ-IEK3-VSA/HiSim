"""The check that every linter rule still reports the mistake it is there for."""
from pathlib import Path
from typing import Dict, Set

import pytest

from scripts.check_lint_rules import Example, LintRuleCheck, Linters

pytestmark = pytest.mark.base

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = """
ruff:
  no-else-raise:
    rule: RET506
    code: |
      A = 1
  no-else-raise (elif):
    rule: RET506
    code: |
      A = 2
pylint:
  invalid-name:
    rule: invalid-name
    code: |
      A = 3
"""


def _repository(folder: Path, moved: str = "no-else-raise") -> Path:
    """Write the two files the check reads."""
    (folder / "scripts").mkdir()
    (folder / LintRuleCheck.EXAMPLES).write_text(EXAMPLES, encoding="utf-8")
    (folder / LintRuleCheck.PYLINT_RULES).write_text(
        f"disable=fixme,\n        # Moved to Ruff (pyproject.toml):\n        # Returns\n        {moved}\n\nenable=all\n", encoding="utf-8"
    )
    return folder


def test_a_mistake_that_a_linter_misses_is_a_fault(tmp_path: Path) -> None:
    """Catches a rule that lost its effect: ruff reports one of the two examples only."""

    def ruff(folder: Path) -> Dict[str, Set[str]]:
        assert (folder / "no_else_raise_elif.py").read_text(encoding="utf-8") == "A = 2\n"
        return {"no_else_raise.py": {"RET506", "F401"}, "no_else_raise_elif.py": {"F401"}}

    checked, faults = LintRuleCheck(_repository(tmp_path), {"ruff": ruff}).faults(["ruff"])

    assert checked == 2
    assert faults == ["ruff does not report RET506 for the example 'no-else-raise (elif)'; it reports ['F401']"]


def test_a_rule_moved_to_ruff_needs_an_example(tmp_path: Path) -> None:
    """Catches a rule that is switched off in pylint because ruff is said to have it, without a proof."""
    check = LintRuleCheck(_repository(tmp_path, moved="no-else-raise,\n        invalid-name"), {})

    assert check.moved_without_example(check.examples()) == ["invalid-name"]


def test_two_examples_with_one_file_name_are_refused(tmp_path: Path) -> None:
    """The second would replace the first, whose rule would then not be checked."""
    root = _repository(tmp_path)
    with (root / LintRuleCheck.EXAMPLES).open("a", encoding="utf-8") as examples:
        examples.write("  invalid name:\n    rule: x\n    code: x\n")

    with pytest.raises(ValueError, match="invalid_name.py"):
        LintRuleCheck(root, {}).examples()


def test_every_moved_rule_of_this_repository_has_an_example() -> None:
    """The list in the pylint configuration and the examples belong together."""
    check = LintRuleCheck(ROOT, {})
    examples = check.examples()

    assert check.moved_without_example(examples) == []
    assert {example.linter for example in examples} == set(Linters(ROOT).by_name)


def test_the_name_of_an_example_names_its_file_and_its_rule() -> None:
    """A variant in parentheses gets a file of its own and counts for the same rule."""
    example = Example("invalid-name (class)", "pylint", "invalid-name", "")

    assert (example.file_name, example.replaced_rule) == ("invalid_name_class.py", "invalid-name")


def test_a_linter_without_a_report_stops_the_check(tmp_path: Path) -> None:
    """A linter that is not installed must not look like one that reports nothing."""
    with pytest.raises(RuntimeError, match="no_such_linter printed no report"):
        Linters(tmp_path)._report("no_such_linter")  # pylint: disable=protected-access


def test_findings_are_collected_by_file_name() -> None:
    """The linters give full, relative or bare paths."""
    assert Linters._per_file([("/a/x.py", "E1"), ("x.py", "E2"), ("b/y.py", "E1")]) == {  # pylint: disable=protected-access
        "x.py": {"E1", "E2"}, "y.py": {"E1"},
    }
