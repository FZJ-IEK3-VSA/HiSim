#!/usr/bin/env python3
"""Check that every linter rule we count on still reports the mistake it is there for.

``scripts/lint_rule_examples.yaml`` holds one small piece of faulty code per rule and names the linter that has to report
it. This script writes each piece into a file of its own, runs the linters on them with the configuration of this
repository and fails when a mistake is not reported::

    python scripts/check_lint_rules.py ruff prospector       # the examples of two linters
    python scripts/check_lint_rules.py                       # the examples of all three

A rule gets lost without anybody noticing when a check moves from one linter to another, when a linter renames a rule, or
when a configuration disables too much: the linters stay green either way. The script also reads the list "Moved to Ruff" in
``pylintrc-critical-only`` and fails when a rule on it has no example, so no rule can be moved without one.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import yaml


@dataclass(frozen=True)
class Example:
    """One piece of faulty code and the linter rule that has to report it."""

    #: The name of the rule or of the variant, for example ``invalid-name (class)``.
    name: str
    linter: str
    #: What the linter prints as the rule: a code of ruff, a name of pylint, a code of prospector's tools.
    rule: str
    code: str

    @property
    def file_name(self) -> str:
        """The name of the example's own file, for example ``invalid_name_class.py``."""
        return re.sub(r"\W+", "_", self.name).strip("_").lower() + ".py"

    @property
    def replaced_rule(self) -> str:
        """The name of the example without its variant, for example ``invalid-name``."""
        return self.name.split(" ")[0]


class Linters:
    """Runs the linters on a folder and returns which rules each file broke."""

    def __init__(self, root: Path) -> None:
        """Take the repository whose configuration files are used."""
        self.root = root
        self.by_name: Dict[str, Callable[[Path], Dict[str, Set[str]]]] = {
            "ruff": self.ruff, "pylint": self.pylint, "prospector": self.prospector,
        }

    def ruff(self, folder: Path) -> Dict[str, Set[str]]:
        """Run ruff with ``pyproject.toml``; it gives no code to code that is no Python, which is called ``invalid-syntax`` here."""
        report = self._report("ruff", "check", "--no-cache", "--config", str(self.root / "pyproject.toml"), "--output-format", "json", str(folder))
        return self._per_file((entry["filename"], entry["code"] or "invalid-syntax") for entry in report)

    def pylint(self, folder: Path) -> Dict[str, Set[str]]:
        """Run pylint with ``pylintrc-critical-only``."""
        files = sorted(str(path) for path in folder.glob("*.py"))
        rules = str(self.root / "pylintrc-critical-only")
        report = self._report("pylint", "--persistent=n", "--rcfile", rules, "--output-format", "json", *files)
        return self._per_file((entry["path"], entry["symbol"]) for entry in report)

    def prospector(self, folder: Path) -> Dict[str, Set[str]]:
        """Run prospector with ``.prospector.yml``."""
        report = self._report("prospector", "--profile", str(self.root / ".prospector.yml"), "--output-format", "json", str(folder))
        return self._per_file((entry["location"]["path"], entry["code"]) for entry in report["messages"])

    @staticmethod
    def _report(linter: str, *arguments: str) -> Any:
        """Run a linter and return its JSON report.

        Raises:
            RuntimeError: If the linter prints no JSON, for example because it is not installed.
        """
        done = subprocess.run([sys.executable, "-m", linter, *arguments], capture_output=True, text=True, check=False)
        try:
            return json.loads(done.stdout)
        except json.JSONDecodeError as error:
            raise RuntimeError(f"{linter} printed no report: {(done.stderr or done.stdout)[-500:]}") from error

    @staticmethod
    def _per_file(findings: Iterable[Tuple[str, str]]) -> Dict[str, Set[str]]:
        """Collect the rules by the name of the file."""
        rules: Dict[str, Set[str]] = {}
        for path, rule in findings:
            rules.setdefault(Path(path).name, set()).add(rule)
        return rules


class LintRuleCheck:
    """Compares what the linters report with what the examples expect."""

    EXAMPLES = "scripts/lint_rule_examples.yaml"
    PYLINT_RULES = "pylintrc-critical-only"
    #: The line in the pylint configuration below which only rules stand that ruff checks.
    MOVED = "# Moved to Ruff"

    def __init__(self, root: Path, linters: Mapping[str, Callable[[Path], Dict[str, Set[str]]]]) -> None:
        """Take the repository and, by name, what runs each linter on a folder."""
        self.root = root
        self.linters = linters

    def examples(self) -> List[Example]:
        """Read the examples.

        Raises:
            ValueError: If two examples would get the same file name.
        """
        listed = yaml.safe_load((self.root / self.EXAMPLES).read_text(encoding="utf-8"))
        examples = [Example(name, linter, str(entry["rule"]), entry["code"]) for linter, entries in listed.items() for name, entry in entries.items()]
        names = [example.file_name for example in examples]
        repeated = sorted({name for name in names if names.count(name) > 1})
        if repeated:
            raise ValueError(f"{self.EXAMPLES}: several examples get the file name {', '.join(repeated)}")
        return examples

    def moved_without_example(self, examples: Sequence[Example]) -> List[str]:
        """Return the rules that pylint leaves to ruff and that no example of ruff covers."""
        _before, _line, after = (self.root / self.PYLINT_RULES).read_text(encoding="utf-8").partition(self.MOVED)
        moved = re.findall(r"^\s+([a-z][a-z0-9-]+),?$", after.split("\n\n", 1)[0], re.MULTILINE)
        covered = {example.replaced_rule for example in examples if example.linter == "ruff"}
        return [rule for rule in moved if rule not in covered]

    def not_reported(self, examples: Sequence[Example], linter: str) -> List[str]:
        """Run one linter on its examples and return a line for each mistake it misses."""
        own = [example for example in examples if example.linter == linter]
        with tempfile.TemporaryDirectory() as folder:
            for example in own:
                (Path(folder) / example.file_name).write_text(example.code, encoding="utf-8", newline="")
            found = self.linters[linter](Path(folder))
        return [
            f"{linter} does not report {example.rule} for the example '{example.name}'; it reports {sorted(found.get(example.file_name, set())) or 'nothing'}"
            for example in own if example.rule not in found.get(example.file_name, set())
        ]

    def faults(self, names: Sequence[str]) -> Tuple[int, List[str]]:
        """Return how many examples the named linters checked, and every fault."""
        examples = self.examples()
        faults = [f"{self.PYLINT_RULES} leaves {rule} to ruff, but {self.EXAMPLES} has no example of ruff for it" for rule in self.moved_without_example(examples)]
        for name in names:
            faults += self.not_reported(examples, name)
        return sum(example.linter in names for example in examples), faults


def main(arguments: Optional[Sequence[str]] = None) -> int:
    """Check the examples of the given linters; return 1 if a mistake goes unreported."""
    root = Path(__file__).resolve().parent.parent
    linters = Linters(root).by_name
    parser = argparse.ArgumentParser(description="Check that every linter rule we count on still reports the mistake it is there for.")
    parser.add_argument("linters", nargs="*", metavar="linter", help=f"which linters to check: {', '.join(linters)}; all of them if none is given")
    names = parser.parse_args(arguments).linters or list(linters)
    unknown = [name for name in names if name not in linters]
    if unknown:
        parser.error(f"unknown linter {', '.join(unknown)}")
    checked, faults = LintRuleCheck(root, linters).faults(names)
    for fault in faults:
        print(fault)
    print(f"{checked} examples checked with {', '.join(names)}, {len(faults)} faults")
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main())
