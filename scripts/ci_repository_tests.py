#!/usr/bin/env python3
"""Print the test files that Pants leaves out and the job ``repository tests`` runs.

Pants runs a test in a sandbox that holds only its declared files, without the ``.git`` directory and without mypy. A test
that scans the whole repository, such as the check of the file sizes, or needs one of the two cannot run there and
carries the tag ``repo_lint`` in its BUILD file. So do the two tests of the LoadProfileGenerator, which need the program
or the real service: Pants would answer from its cache, which proves nothing about either. The workflow ``tests
(pants)`` runs these files in a job of their own, with the list this script prints::

    python scripts/ci_repository_tests.py
    pytest $(python scripts/ci_repository_tests.py)

The list comes from the BUILD files, so a file that gets the tag is run there without a change of the workflow.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import ClassVar, Dict, Iterator, List


class RepositoryTestError(Exception):
    """The BUILD files do not say clearly which test files carry the tag."""


class RepositoryTests:
    """Reads from the BUILD files of the repository which test files carry the tag ``repo_lint``."""

    #: The tag that keeps a test file out of the Pants runs.
    TAG: ClassVar[str] = "repo_lint"
    #: The repository this script belongs to.
    ROOT: ClassVar[Path] = Path(__file__).resolve().parent.parent

    @classmethod
    def of_build_file(cls, build_file: Path) -> List[Path]:
        """Return the test files that one BUILD file gives the tag, in the order it names them.

        The tag is read from the ``overrides`` of ``python_tests``, the one place where it is used. Example: the entry
        ``"test_file_size.py": {"tags": ["repo_lint"]}`` of ``tests/BUILD`` gives ``tests/test_file_size.py``.

        Args:
            build_file: The BUILD file.

        Returns:
            The paths, in the directory of the BUILD file.

        Raises:
            RepositoryTestError: If the tag stands where it is not read, or names a file that does not exist. Such a
                file would run neither in Pants nor in the job of its own.
        """
        tree = ast.parse(build_file.read_text(encoding="utf-8"), filename=str(build_file))
        names = [name for entries in cls._overrides(tree) for name, fields in entries.items() if cls._has_tag(fields)]
        uses = sum(isinstance(node, ast.Constant) and node.value == cls.TAG for node in ast.walk(tree))
        if uses != len(names):
            raise RepositoryTestError(
                f"{build_file} uses the tag {cls.TAG} {uses} times, and {len(names)} of them are in an entry of overrides for one file. "
                "Give each file its own entry in the overrides of python_tests."
            )
        files = [build_file.parent / name for name in names]
        missing = [str(file) for file in files if not file.is_file()]
        if missing:
            raise RepositoryTestError(f"{build_file} gives the tag {cls.TAG} to files that do not exist: {', '.join(missing)}")
        return files

    @staticmethod
    def _overrides(tree: ast.AST) -> Iterator[Dict[str, ast.expr]]:
        """Yield the ``overrides`` of every ``python_tests`` target: its fields by file name, for entries of one file."""
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "python_tests"):
                continue
            for keyword in node.keywords:
                if keyword.arg == "overrides" and isinstance(keyword.value, ast.Dict):
                    entries = zip(keyword.value.keys, keyword.value.values, strict=True)
                    yield {key.value: fields for key, fields in entries if isinstance(key, ast.Constant) and isinstance(key.value, str)}

    @classmethod
    def _has_tag(cls, fields: ast.expr) -> bool:
        """Return whether the fields of one entry, ``{"tags": [...], ...}``, hold the tag."""
        if not isinstance(fields, ast.Dict):
            return False
        tags = [value for key, value in zip(fields.keys, fields.values, strict=True) if isinstance(key, ast.Constant) and key.value == "tags"]
        return any(isinstance(node, ast.Constant) and node.value == cls.TAG for value in tags for node in ast.walk(value))

    @classmethod
    def of_repository(cls, root: Path) -> List[str]:
        """Return the tagged test files of a repository as sorted paths relative to it.

        Args:
            root: The root of the repository. Every file called ``BUILD`` or ``BUILD.<something>`` is read, as Pants does.

        Returns:
            The paths, ``["tests/renovisor/test_contract.py", "tests/test_file_size.py", ...]``.

        Raises:
            RepositoryTestError: If there is none. pytest without a file name would run the whole suite.
        """
        build_files = [path for pattern in ("BUILD", "BUILD.*") for path in root.rglob(pattern) if path.is_file()]
        files = [file.relative_to(root).as_posix() for build_file in build_files for file in cls.of_build_file(build_file)]
        if not files:
            raise RepositoryTestError(f"no BUILD file under {root} gives a test file the tag {cls.TAG}")
        return sorted(files)


def main() -> int:
    """Print the files of this repository, one per line."""
    print("\n".join(RepositoryTests.of_repository(RepositoryTests.ROOT)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
