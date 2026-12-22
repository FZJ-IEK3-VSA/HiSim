"""Tests for scripts/prove_golden_rename.py: what counts as a rename that changed the goldens' keys and no value."""

import json
import pathlib
import subprocess
from typing import Any, ClassVar, Dict

import pytest

from scripts.prove_golden_rename import GoldenRename

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class Goldens:
    """A golden of two KPIs, one of which names the renamed component."""

    #: The rename under test.
    NAMES: ClassVar[Dict[str, str]] = {"Old": "New"}

    @staticmethod
    def of(name: str, value: Any = 1.5) -> Dict[str, Any]:
        """Return the golden of a component name and the value of its KPI."""
        return {
            f"BUI1.Residents.Electricity ({name})": {"name": "Electricity", "source": {"member": name, "name": name}, "value": value},
            "BUI1.PV.Yield (PVSystem)": {"name": "Yield", "source": {"member": "PVSystem", "name": "PVSystem"}, "value": 2},
        }


def test_only_the_renamed_texts_may_differ() -> None:
    """Catches a changed value, a type changed from int to float, a source left with the old name, and a KPI lost or added."""
    before, after = Goldens.of("Old"), Goldens.of("New")
    key = "BUI1.Residents.Electricity (New)"
    assert GoldenRename.differences(before, after, Goldens.NAMES) == []

    assert GoldenRename.differences(before, Goldens.of("New", 1.5000000000000002), Goldens.NAMES) == [key]
    assert GoldenRename.differences(Goldens.of("Old", 1), Goldens.of("New", 1.0), Goldens.NAMES) == [key]
    assert GoldenRename.differences(before, {**after, key: {**after[key], "source": {"member": "New", "name": "Old"}}}, Goldens.NAMES) == [key]
    assert GoldenRename.differences(before, {**after, "BUI1.X": 1}, Goldens.NAMES) == ["BUI1.X"]
    assert GoldenRename.differences(before, before, Goldens.NAMES) == [key, "BUI1.Residents.Electricity (Old)"]


def test_two_keys_that_become_one_are_refused() -> None:
    """Catches a rename onto a name that is already taken, which would drop a KPI without a trace."""
    assert GoldenRename.renamed({"a (Old)": [1, "Old", None]}, Goldens.NAMES) == {"a (New)": [1, "New", None]}
    with pytest.raises(ValueError, match="makes two keys of one object the same"):
        GoldenRename.renamed({"a (Old)": 1, "a (New)": 2}, Goldens.NAMES)


def test_every_file_of_either_state_is_compared(tmp_path: pathlib.Path) -> None:
    """Catches a golden left out of the proof because it was added or deleted with the rename."""
    directory = tmp_path / GoldenRename.DIRECTORY
    directory.mkdir()

    def git(*arguments: str) -> None:
        """Run git in the scratch repository."""
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *arguments], cwd=tmp_path, check=True, capture_output=True)

    (directory / "kept.json").write_text(json.dumps(Goldens.of("Old")), encoding="utf-8")
    (directory / "deleted.json").write_text("{}", encoding="utf-8")
    git("init", "-q")
    git("add", ".")
    git("commit", "-q", "-m", "before")
    (directory / "kept.json").write_text(json.dumps(Goldens.of("New")), encoding="utf-8")
    (directory / "deleted.json").unlink()
    (directory / "added.json").write_text("{}", encoding="utf-8")

    assert GoldenRename.of_repository(tmp_path, "HEAD", Goldens.NAMES) == {"added.json": ["(file)"], "deleted.json": ["(file)"], "kept.json": []}
