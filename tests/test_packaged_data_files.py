"""Every data file HiSim reads is listed in `setup.py`, so an installed HiSim has it.

Tests run from a checkout, where every file is there. Without its line in `setup.py` a file is missing only in an
installed HiSim: every other check passes, and a calculation that reads it fails.
"""

import ast
from pathlib import Path, PurePosixPath
from typing import List

import pytest

pytestmark = pytest.mark.base


class PackagedData:
    """The `package_data` patterns of `setup.py` and the data files they have to match."""

    REPOSITORY = Path(__file__).resolve().parents[1]
    #: The file types HiSim reads. Pages for readers (`README.md`), notebooks and drawings (`.svg`) need no line.
    SUFFIXES = (".csv", ".jpg", ".json", ".png", ".vendored", ".yaml")
    #: `MANIFEST.in` packages these files whole (``recursive-include hisim/inputs *``).
    PACKAGED_BY_MANIFEST = "inputs"
    #: Settings of a tool that runs from a checkout only, never read by an installed HiSim.
    CHECKOUT_ONLY = ("building_sizer_utils/interface_configs/example_modular_household_config.json",)

    @classmethod
    def patterns(cls) -> List[str]:
        """Return the patterns `setup.py` states for the package `hisim`, read without running it."""
        tree = ast.parse((cls.REPOSITORY / "setup.py").read_text(encoding="utf-8"))
        call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "setup")
        patterns: List[str] = ast.literal_eval(next(keyword.value for keyword in call.keywords if keyword.arg == "package_data"))["hisim"]
        return patterns

    @classmethod
    def files(cls) -> List[PurePosixPath]:
        """Return every data file below `hisim`, as a path relative to it."""
        package = cls.REPOSITORY / "hisim"
        found = [PurePosixPath(path.relative_to(package).as_posix()) for path in package.rglob("*") if path.is_file() and path.suffix in cls.SUFFIXES]
        return sorted(path for path in found if path.parts[0] != cls.PACKAGED_BY_MANIFEST and str(path) not in cls.CHECKOUT_ONLY)

    @classmethod
    def missing(cls, files: List[PurePosixPath], patterns: List[str]) -> List[str]:
        """Return the files no pattern matches; a pattern matches a whole path, segment by segment."""
        return [str(path) for path in files if not any(len(path.parts) == len(PurePosixPath(item).parts) and path.match(item) for item in patterns)]


def test_every_data_file_is_packaged() -> None:
    """A file that is missing here needs its line in `package_data`."""
    files = PackagedData.files()
    assert {PurePosixPath("renovisor/insulation_price_growth.yaml"), PurePosixPath("postprocessing/report/hisim_logo.png")} < set(files)
    assert not PackagedData.missing(files, PackagedData.patterns())


def test_a_pattern_matches_a_whole_path() -> None:
    """`cost_database/*.json` packages the files of that directory and none below it."""
    files = [PurePosixPath("cost_database/a.json"), PurePosixPath("cost_database/estimates/b.json"), PurePosixPath("a.json")]
    assert PackagedData.missing(files, ["cost_database/*.json"]) == ["cost_database/estimates/b.json", "a.json"]
