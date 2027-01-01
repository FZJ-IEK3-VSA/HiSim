"""Tests for recording-child bytecode caching, CLI lazy imports, and parser help defaults.

A fleet or grouped recording spawns one child interpreter per setup/probe, so child start-up is
repeated dozens of times. These tests pin:
1. ``ChildRecorder.environment`` reuses a per-user bytecode cache outside the checkout (even when
   ``PYTHONDONTWRITEBYTECODE=1`` is inherited from the test container), respects an explicit
   operator ``PYTHONPYCACHEPREFIX``, treats a blank ``PYTHONPYCACHEPREFIX`` as unset, and refuses
   to enable bytecode writing if the temporary directory points inside the repository tree.
2. Importing ``hisim.cli`` does not eagerly import heavy plotting, workbook, executor, or
   setup-rule packages.
3. The CLI parser help strings continue to match the canonical schema, output-directory, and
   grouping-overview constants.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from hisim.cli import build_parser
from hisim.energy_system.assemblies.schema import AssemblySchemaBuilder
from hisim.energy_system.recording.child_recorder import ChildRecorder
from hisim.energy_system.recording.grouping_overview import OverviewPage
from hisim.energy_system.recording.session import RecordingSession
from hisim.energy_system.schema_export import default_schema_path

pytestmark = pytest.mark.base


def test_recording_child_shares_per_user_bytecode_cache_outside_checkout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Clears inherited PYTHONDONTWRITEBYTECODE and creates a per-user cache outside the checkout."""
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.delenv("PYTHONPYCACHEPREFIX", raising=False)
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))

    environment = ChildRecorder.environment()

    assert "PYTHONDONTWRITEBYTECODE" not in environment
    cache_dir = Path(environment["PYTHONPYCACHEPREFIX"])
    expected_name = (
        f"{ChildRecorder.BYTECODE_CACHE_DIRECTORY}-{os.getuid()}"
        if hasattr(os, "getuid")
        else ChildRecorder.BYTECODE_CACHE_DIRECTORY
    )
    assert cache_dir == tmp_path.resolve() / expected_name
    assert cache_dir.is_dir()
    assert not cache_dir.is_relative_to(Path(ChildRecorder.package_root()).resolve())


def test_recording_child_treats_blank_cache_prefix_as_unset_and_keeps_explicit_prefix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An empty PYTHONPYCACHEPREFIX falls back to the temp cache; a non-empty explicit path is kept."""
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.setenv("PYTHONPYCACHEPREFIX", "   ")
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))

    blank_env = ChildRecorder.environment()
    assert "PYTHONDONTWRITEBYTECODE" not in blank_env
    assert Path(blank_env["PYTHONPYCACHEPREFIX"]).parent == tmp_path.resolve()

    explicit = str(tmp_path / "operator-cache")
    monkeypatch.setenv("PYTHONPYCACHEPREFIX", explicit)
    explicit_env = ChildRecorder.environment()
    assert explicit_env["PYTHONPYCACHEPREFIX"] == explicit
    assert "PYTHONDONTWRITEBYTECODE" not in explicit_env
    assert explicit_env["PYTHONPATH"].split(os.pathsep)[0] == ChildRecorder.package_root()


def test_recording_child_never_writes_bytecode_inside_checkout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the temporary directory points inside the checkout, bytecode writing stays disabled."""
    inside_checkout = Path(ChildRecorder.package_root()).resolve() / "hisim"
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.delenv("PYTHONPYCACHEPREFIX", raising=False)
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(inside_checkout))

    environment = ChildRecorder.environment()

    assert "PYTHONPYCACHEPREFIX" not in environment
    assert environment.get("PYTHONDONTWRITEBYTECODE") == "1"


def test_recording_child_refuses_symlinked_bytecode_cache_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """If the per-user temp cache path is a symlink, bytecode writing stays disabled."""
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.delenv("PYTHONPYCACHEPREFIX", raising=False)
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    target = tmp_path / "real-dir"
    target.mkdir()
    suffix = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
    (tmp_path / f"{ChildRecorder.BYTECODE_CACHE_DIRECTORY}{suffix}").symlink_to(target)

    environment = ChildRecorder.environment()

    assert "PYTHONPYCACHEPREFIX" not in environment
    assert environment.get("PYTHONDONTWRITEBYTECODE") == "1"


def test_importing_hisim_cli_defers_heavy_subpackages() -> None:
    """Importing ``hisim.cli`` and building its parser must not import plotting, workbook, or executor modules."""
    probe = (
        "import sys; "
        "import hisim.cli; "
        "hisim.cli.build_parser(); "
        "forbidden = ["
        "  'matplotlib', 'openpyxl', 'pandas', 'pvlib', "
        "  'hisim.postprocessing', 'hisim.energy_system.executor', "
        "  'hisim.energy_system.recording.session'"
        "]; "
        "loaded = [name for name in forbidden if name in sys.modules]; "
        "assert not loaded, f'eagerly imported: {loaded}'"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def _subparser_choices(parser: object) -> dict[str, object]:
    """Return the subparser mapping of an argparse parser."""
    actions = getattr(parser, "_actions", ())
    for action in actions:
        choices = getattr(action, "choices", None)
        if isinstance(choices, dict):
            return choices
    raise AssertionError(f"Parser {parser!r} has no subparsers")


def test_cli_help_defaults_match_canonical_constants() -> None:
    """Parser help text stays synchronized with the canonical schema, directory, and overview constants."""
    parser = build_parser()
    es_parser = _subparser_choices(parser)["energy-system"]
    es_verbs = _subparser_choices(es_parser)

    schema_help = str(getattr(es_verbs["schema"], "format_help")())
    assert str(default_schema_path()) in schema_help
    assert AssemblySchemaBuilder.FILENAME in schema_help

    record_help = str(getattr(es_verbs["record"], "format_help")())
    assert f"{RecordingSession.DEFAULT_OUTPUT_DIRECTORY}/" in record_help

    grouping_actions = _subparser_choices(es_verbs["grouping"])
    overview_help = str(getattr(grouping_actions["overview"], "format_help")())
    assert OverviewPage.DEFAULT_OUTPUT in overview_help
