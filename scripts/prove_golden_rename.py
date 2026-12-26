#!/usr/bin/env python3
"""Proves that a rename of components changed the goldens' keys and no value: compares every golden with an earlier commit.

Usage::

    python scripts/prove_golden_rename.py BASE_COMMIT UTSPConnector=Household

Every KPI of every golden of ``BASE_COMMIT`` has to stand in today's golden of the same name under the renamed key, with the
renamed ``name`` and ``source`` and everything else equal, a value to its last digit, and no KPI may be new. It prints one line
per golden and exits with 1 if one differs. It compares two committed states and runs nothing: whether a golden still is what
HiSim computes is the golden gate's question.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence


class GoldenRename:
    """Compares goldens under a rename of component names."""

    #: Where the goldens are, below the repository's root.
    DIRECTORY = "golden_references"

    @classmethod
    def renamed(cls, value: Any, names: Dict[str, str]) -> Any:
        """Return a golden's content with every old component name replaced, in keys and texts, and every number as it is.

        Example: ``{"Residents' total electricity consumption (UTSPConnector)": 1.5}`` becomes
        ``{"Residents' total electricity consumption (Household)": 1.5}``.

        Args:
            value: the parsed content, or a part of it.
            names: the old names, each with its new one.

        Returns:
            Any: the renamed content.

        Raises:
            ValueError: if two keys of one object become the same.
        """
        if isinstance(value, dict):
            result = {cls.renamed(key, names): cls.renamed(entry, names) for key, entry in value.items()}
            if len(result) != len(value):
                raise ValueError(f"The rename {names} makes two keys of one object the same.")
            return result
        if isinstance(value, list):
            return [cls.renamed(entry, names) for entry in value]
        if isinstance(value, str):
            for old, new in names.items():
                value = value.replace(old, new)
        return value

    @classmethod
    def differences(cls, before: Dict[str, Any], after: Dict[str, Any], names: Dict[str, str]) -> List[str]:
        """Return the keys at which a golden is not its earlier state under the rename; empty when it is.

        Numbers are compared as JSON writes them, so an int and an equal float differ.

        Args:
            before: the earlier content.
            after: today's content.
            names: the old names, each with its new one.

        Returns:
            List[str]: the keys, sorted, those that stand in only one of the two included.
        """
        expected = cls.renamed(before, names)
        return sorted(
            key for key in expected.keys() | after.keys()
            if key not in expected or key not in after or json.dumps(expected[key], sort_keys=True) != json.dumps(after[key], sort_keys=True)
        )

    @classmethod
    def of_repository(cls, root: Path, commit: str, names: Dict[str, str]) -> Dict[str, List[str]]:
        """Return the differences of every golden of a commit or of today, by file name.

        Args:
            root: the repository's root.
            commit: the earlier commit.
            names: the old names, each with its new one.

        Returns:
            Dict[str, List[str]]: one entry per file; a file that stands in only one of the two has the one entry ``(file)``.
        """
        listed = subprocess.run(["git", "ls-tree", "--name-only", commit, f"{cls.DIRECTORY}/"], cwd=root, capture_output=True, text=True, check=True)
        earlier = {Path(path).name for path in listed.stdout.split() if path.endswith(".json")}
        today = {path.name for path in (root / cls.DIRECTORY).glob("*.json")}
        found: Dict[str, List[str]] = {}
        for name in sorted(earlier | today):
            if name not in earlier or name not in today:
                found[name] = ["(file)"]
                continue
            shown = subprocess.run(["git", "show", f"{commit}:{cls.DIRECTORY}/{name}"], cwd=root, capture_output=True, text=True, check=True)
            found[name] = cls.differences(json.loads(shown.stdout), json.loads((root / cls.DIRECTORY / name).read_text(encoding="utf-8")), names)
        return found


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Compare every golden with the commit named and return the exit code."""
    parser = argparse.ArgumentParser(description="Prove that a rename changed the goldens' keys and no value.")
    parser.add_argument("commit", help="the commit before the rename")
    parser.add_argument("names", nargs="+", metavar="OLD=NEW", help="a renamed component")
    arguments = parser.parse_args(argv)
    names = dict(pair.split("=", 1) for pair in arguments.names)
    found = GoldenRename.of_repository(Path(__file__).resolve().parents[1], arguments.commit, names)
    for name, keys in found.items():
        print(f"{name}: {'equal under the rename' if not keys else 'DIFFERS at ' + ', '.join(keys)}")
    wrong = sum(1 for keys in found.values() if keys)
    print(f"{len(found) - wrong} of {len(found)} files equal under the rename.")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
