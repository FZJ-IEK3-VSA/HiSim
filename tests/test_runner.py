"""Unit tests for ``scripts/runner.py``.

Cover the config schema, filtering, SimulationParameters construction, setup-path
resolution, pair selection, environment metadata, and the ``run_all`` orchestrator
with an injected fake ``run_one``. All tests are tagged ``pytest.mark.base`` and
run without executing any HiSim simulation.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest
import yaml

from hisim.loadtypes import LpgSourceKind
from hisim.lpg.service import PylpgServiceSource
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from scripts.runner import (
    ChildRuns,
    GoldenConfig,
    ParameterSetConfig,
    RunResult,
    SetupConfig,
    add_lpg_source_argument,
    build_simulation_parameters,
    config_hash,
    environment_metadata,
    filter_config,
    load_config,
    parse_pair,
    read_layout_faults,
    resolve_composed_path,
    resolve_twin_path,
    resolve_setup_path,
    run_all,
    run_all_yaml,
    run_modes,
    run_one,
    select_pairs,
    with_lpg_source,
)

pytestmark = pytest.mark.base

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_CONFIG = REPO_ROOT / "scripts" / "golden_config.json"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _minimal_config_dict() -> dict[str, Any]:
    return {
        "check_subdir": "golden-ref-check",
        "setups": [
            {"id": "setup_a", "path": "system_setups/simple_system_setup_one.py"},
        ],
        "parameter_sets": [
            {
                "id": "one_week_60s",
                "factory": "one_week_only",
                "year": 2021,
                "seconds_per_timestep": 60,
                "post_processing_options": ["COMPUTE_KPIS", "WRITE_KPIS_TO_JSON"],
            },
        ],
    }


def _write_config(tmp_path: Path, data: dict[str, Any]) -> Path:
    p = tmp_path / "config.json"
    p.write_text(json.dumps(data))
    return p


# --------------------------------------------------------------------------- #
# load_config
# --------------------------------------------------------------------------- #
def test_load_config_happy_path(tmp_path: Path) -> None:
    """A well-formed config parses into a ``GoldenConfig`` with expected fields."""
    cfg = load_config(_write_config(tmp_path, _minimal_config_dict()))
    assert isinstance(cfg, GoldenConfig)
    assert cfg.check_subdir == "golden-ref-check"
    assert cfg.setups[0].id == "setup_a"
    ps = cfg.parameter_sets[0]
    assert ps.factory == "one_week_only"
    assert ps.post_processing_options == ["COMPUTE_KPIS", "WRITE_KPIS_TO_JSON"]
    assert ps.nondeterministic is False


def test_load_config_reads_the_recorded_seconds_and_refuses_a_malformed_entry(tmp_path: Path) -> None:
    """The runner reads the weights the matrix reads, for the per-pair timeout, and refuses a typo alike."""
    data = _minimal_config_dict()
    data["setups"][0]["seconds"] = {"one_week_60s": 42}
    setup = load_config(_write_config(tmp_path, data)).setups[0]
    assert setup.recorded_seconds("one_week_60s") == 42.0
    assert setup.recorded_seconds("unrecorded") == 120.0  # golden_matrix.DEFAULT_PAIR_SECONDS

    data["setups"][0]["seconds"] = {"one_week_60s": "42"}
    with pytest.raises(ValueError, match="positive numbers"):
        load_config(_write_config(tmp_path, data))


def test_load_config_missing_file_raises(tmp_path: Path) -> None:
    """A missing config file raises ``FileNotFoundError``."""
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "nope.json")


def test_load_config_empty_setups_raises(tmp_path: Path) -> None:
    """A config with no setups is rejected."""
    data = _minimal_config_dict()
    data["setups"] = []
    with pytest.raises(ValueError, match="setups"):
        load_config(_write_config(tmp_path, data))


def test_load_config_unknown_factory_raises(tmp_path: Path) -> None:
    """An unknown SimulationParameters factory name is rejected."""
    data = _minimal_config_dict()
    data["parameter_sets"][0]["factory"] = "nonexistent_factory"
    with pytest.raises(ValueError, match="nonexistent_factory"):
        load_config(_write_config(tmp_path, data))


def test_load_config_unknown_option_raises(tmp_path: Path) -> None:
    """An unknown post-processing option name is rejected."""
    data = _minimal_config_dict()
    data["parameter_sets"][0]["post_processing_options"] = ["FAKE_OPTION"]
    with pytest.raises(ValueError, match="FAKE_OPTION"):
        load_config(_write_config(tmp_path, data))


def test_load_config_real_file_setups_and_params() -> None:
    """The shipped config declares uniquely-named setups and 7 parameter sets; the week sets plot the Sankey.

    They are the January, the July and the October week and the full year at 60 s, and the January week, the
    October week and the full year at 900 s, RenoVisor's step length (hisim-repo-cleanup-o6a.35). Each id ends in the set's step length,
    so a golden's file name says which step it pins.
    """
    cfg = load_config(REAL_CONFIG)
    assert cfg.setups  # non-empty
    ids = [s.id for s in cfg.setups]
    assert len(ids) == len(set(ids))  # setup ids are unique
    assert [(p.id, p.factory, p.seconds_per_timestep) for p in cfg.parameter_sets] == [
        ("one_week_60s", "one_week_only", 60),
        ("july_week_60s", "one_week_july", 60),
        ("october_week_60s", "one_week_october", 60),
        ("full_year_60s", "full_year", 60),
        ("one_week_900s", "one_week_only", 900),
        ("october_week_900s", "one_week_october", 900),
        ("full_year_900s", "full_year", 900),
    ]
    # The week sets also lay out every pair's Sankey figure, so a layout fault fails the golden check (status
    # layout_fault); the full-year sets follow in Sankey PR 7.
    week_sets = {"one_week_60s", "july_week_60s", "october_week_60s", "one_week_900s", "october_week_900s"}
    for ps in cfg.parameter_sets:
        assert set(ps.post_processing_options) == {
            "COMPUTE_OPEX",
            "COMPUTE_CAPEX",
            "COMPUTE_KPIS",
            "WRITE_KPIS_TO_JSON",
        } | ({"PLOT_SANKEY"} if ps.id in week_sets else set())


def test_load_config_real_file_setups_exist_on_disk() -> None:
    """Every entry of the shipped config resolves to an existing ``.py`` setup or energy-system file."""
    cfg = load_config(REAL_CONFIG)
    for setup in cfg.setups:
        resolved = resolve_setup_path(setup, REPO_ROOT)
        assert resolved.exists()
        assert resolved.suffix == ".py" or setup.is_energy_system_file()


# --------------------------------------------------------------------------- #
# filter_config / select_pairs
# --------------------------------------------------------------------------- #
def _sample_config() -> GoldenConfig:
    return GoldenConfig(
        check_subdir="golden-ref-check",
        setups=[SetupConfig("s1", "a.py"), SetupConfig("s2", "b.py")],
        parameter_sets=[
            ParameterSetConfig("p1", "one_week_only", 2021, 60, ["COMPUTE_KPIS"]),
            ParameterSetConfig("p2", "full_year", 2021, 60, ["COMPUTE_KPIS"]),
        ],
    )


def test_select_pairs_cartesian() -> None:
    """``select_pairs`` yields the full setup x parameter-set cartesian product."""
    pairs = select_pairs(_sample_config())
    assert [(s.id, p.id) for s, p in pairs] == [
        ("s1", "p1"), ("s1", "p2"), ("s2", "p1"), ("s2", "p2"),
    ]


def test_filter_config_by_setup_and_param() -> None:
    """Filtering by setup and param narrows the config to a single pair."""
    cfg = filter_config(_sample_config(), setup_id="s2", param_id="p1")
    assert [s.id for s in cfg.setups] == ["s2"]
    assert [p.id for p in cfg.parameter_sets] == ["p1"]
    assert len(select_pairs(cfg)) == 1


def test_filter_config_unknown_setup_raises() -> None:
    """Filtering by an unknown setup id raises ``ValueError``."""
    with pytest.raises(ValueError, match="ghost"):
        filter_config(_sample_config(), setup_id="ghost")


def test_filter_config_unknown_param_raises() -> None:
    """Filtering by an unknown parameter-set id raises ``ValueError``."""
    with pytest.raises(ValueError, match="pX"):
        filter_config(_sample_config(), param_id="pX")


# --------------------------------------------------------------------------- #
# build_simulation_parameters
# --------------------------------------------------------------------------- #
def test_build_simulation_parameters_sets_fields() -> None:
    """``build_simulation_parameters`` populates dates, timestep, dir, and options."""
    ps = ParameterSetConfig("t", "one_day_only", 2021, 60, ["COMPUTE_KPIS", "WRITE_KPIS_TO_JSON"])
    params = build_simulation_parameters(ps, "/tmp/rd")
    assert params.result_directory == "/tmp/rd"
    assert params.seconds_per_timestep == 60
    assert params.start_date == datetime.datetime(2021, 1, 1)
    assert params.end_date == datetime.datetime(2021, 1, 2)
    assert PostProcessingOptions.COMPUTE_KPIS in params.post_processing_options
    assert PostProcessingOptions.WRITE_KPIS_TO_JSON in params.post_processing_options
    assert len(params.post_processing_options) == 2


def test_the_source_of_the_command_line_reaches_every_pair_and_its_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches ``--lpg-source`` lost on the way to a child process, which would compute a household on the CI runner.

    The child is replaced by a program that ends at once, and its command line is kept. Without the option the payload states
    no source, so the run has the default of ``SimulationParameters``.
    """
    payloads: list[dict[str, Any]] = []

    def command(_cls: type[ChildRuns], payload: str) -> list[str]:
        """Keep the payload and start a program that does nothing."""
        payloads.append(json.loads(payload))
        return [sys.executable, "-c", ""]

    monkeypatch.setattr(ChildRuns, "command", classmethod(command))
    config = _sample_config()
    parser = argparse.ArgumentParser()
    add_lpg_source_argument(parser)
    assert with_lpg_source(config, parser.parse_args([]).lpg_source) is config
    assert build_simulation_parameters(config.parameter_sets[0], "/tmp/rd").lpg_source is SimulationParameters.DEFAULT_LPG_SOURCE

    for kind in LpgSourceKind:
        chosen = with_lpg_source(config, parser.parse_args(["--lpg-source", kind.name]).lpg_source)
        assert len(chosen.parameter_sets) == len(config.parameter_sets) and chosen.setups == config.setups
        for parameter_set in chosen.parameter_sets:
            ChildRuns.run_in_child(chosen.setups[0], parameter_set, str(tmp_path / "run"), REPO_ROOT, "python", tmp_path)
            in_the_child = ParameterSetConfig(**payloads.pop()["parameter_set"])
            assert build_simulation_parameters(in_the_child, "/tmp/rd").lpg_source is kind


def test_build_simulation_parameters_invalid_factory_raises() -> None:
    """An invalid factory name raises ``ValueError`` when building parameters."""
    ps = ParameterSetConfig("t", "nope", 2021, 60, ["COMPUTE_KPIS"])
    with pytest.raises(ValueError, match="nope"):
        build_simulation_parameters(ps, "/tmp/x")


# --------------------------------------------------------------------------- #
# resolve_setup_path
# --------------------------------------------------------------------------- #
def test_resolve_setup_path_finds_file() -> None:
    """``resolve_setup_path`` returns the existing file for a valid setup path."""
    setup = SetupConfig("simple", "energy_systems/simple_system_setup_one.energy_system.yaml")
    resolved = resolve_setup_path(setup, REPO_ROOT)
    assert resolved.exists() and resolved.name == "simple_system_setup_one.energy_system.yaml"


def test_resolve_setup_path_missing_raises() -> None:
    """``resolve_setup_path`` raises ``FileNotFoundError`` for a missing setup file."""
    with pytest.raises(FileNotFoundError):
        resolve_setup_path(SetupConfig("ghost", "system_setups/nope.py"), REPO_ROOT)


# --------------------------------------------------------------------------- #
# Entries that name an energy-system file instead of a Python setup
# --------------------------------------------------------------------------- #
GAS_BOILER_HOUSEHOLD = SetupConfig("gas_boiler_household", "energy_systems/gas_boiler_household.energy_system.yaml")


def test_an_energy_system_file_is_told_apart_from_a_python_setup() -> None:
    """The entry kind follows the suffixes the command line dispatches on, and nothing else.

    A ``.py`` setup, a plain ``.yaml`` file (a simulation-parameters file carries that suffix too)
    and a ``.json`` file are not energy-system files; both spellings of the compound suffix are.
    """
    assert GAS_BOILER_HOUSEHOLD.is_energy_system_file()
    assert SetupConfig("b", "energy_systems/other.energy_system.yml").is_energy_system_file()
    assert not SetupConfig("c", "system_setups/simple_system_setup_one.py").is_energy_system_file()
    assert not SetupConfig("d", "simulation_parameters/one_day.simulation.yaml").is_energy_system_file()
    assert not SetupConfig("e", "system_setups/basic_household.simulation.json").is_energy_system_file()


def test_the_shipped_config_lists_the_gas_boiler_household_file_for_every_horizon() -> None:
    """The YAML-only reference system is a golden entry, as itself, with a pair for each parameter set."""
    cfg = load_config(REAL_CONFIG)
    entry = next(setup for setup in cfg.setups if setup.id == GAS_BOILER_HOUSEHOLD.id)
    assert entry.path == GAS_BOILER_HOUSEHOLD.path
    pairs = [param.id for setup, param in select_pairs(cfg) if setup.id == entry.id]
    assert pairs == [
        "one_week_60s", "july_week_60s", "october_week_60s", "full_year_60s", "one_week_900s", "october_week_900s", "full_year_900s",
    ]


def test_resolve_setup_path_accepts_an_energy_system_file_and_refuses_other_files() -> None:
    """An energy-system file resolves like a ``.py`` setup; a file of another kind is refused by name."""
    resolved = resolve_setup_path(GAS_BOILER_HOUSEHOLD, REPO_ROOT)
    assert resolved == (REPO_ROOT / GAS_BOILER_HOUSEHOLD.path).resolve()
    parameters_file = SetupConfig("params", "simulation_parameters/one_day_15min_export.simulation.yaml")
    assert (REPO_ROOT / parameters_file.path).exists()
    with pytest.raises(FileNotFoundError, match="energy_system.yaml"):
        resolve_setup_path(parameters_file, REPO_ROOT)


def test_an_energy_system_file_is_its_own_yaml_twin() -> None:
    """YAML mode runs the entry's own file: it has no recorded twin, and none is looked for."""
    own_file = (REPO_ROOT / "energy_systems" / "gas_boiler_household.energy_system.yaml").resolve()
    assert resolve_twin_path(GAS_BOILER_HOUSEHOLD, REPO_ROOT) == own_file


def test_python_mode_runs_an_energy_system_file_through_the_declarative_executor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In python mode an energy-system entry goes to ``run_energy_system_file``, a ``.py`` setup to ``hisim_main``.

    No simulation runs: both entry points are replaced by recorders that raise, and ``run_one``
    files the raise as the pair's ``run_error``. Catches an energy-system file handed to
    ``hisim_main.main`` (which imports it as a Python module), and a Python setup that would no
    longer reach ``hisim_main.main``.
    """
    called: list[tuple[str, str]] = []

    def fake_run_energy_system_file(path: Path, _params: Any) -> None:
        called.append(("run_energy_system_file", Path(path).name))
        raise RuntimeError("recorded")

    def fake_hisim_main(path_to_module: str, _params: Any = None) -> str:
        called.append(("hisim_main.main", Path(path_to_module).name))
        raise RuntimeError("recorded")

    monkeypatch.setattr("scripts.runner.run_energy_system_file", fake_run_energy_system_file)
    monkeypatch.setattr("hisim.hisim_main.main", fake_hisim_main)
    week = ParameterSetConfig("p", "one_week_only", 2021, 60, ["COMPUTE_KPIS", "WRITE_KPIS_TO_JSON"])
    synthetic_py = tmp_path / "synthetic_setup.py"
    synthetic_py.write_text("", encoding="utf-8")
    python_setup = SetupConfig("simple", synthetic_py.name)

    result_yaml = run_one(GAS_BOILER_HOUSEHOLD, week, str(tmp_path / GAS_BOILER_HOUSEHOLD.id), REPO_ROOT)
    assert result_yaml.error is not None and "recorded" in result_yaml.error
    result_py = run_one(python_setup, week, str(tmp_path / python_setup.id), tmp_path)
    assert result_py.error is not None and "recorded" in result_py.error

    assert called == [
        ("run_energy_system_file", "gas_boiler_household.energy_system.yaml"),
        ("hisim_main.main", "synthetic_setup.py"),
    ]


def test_all_golden_setups_have_recorded_twins() -> None:
    """Every setup in the shipped config has a recorded ``.energy_system.yaml`` twin for YAML mode."""
    cfg = load_config(REAL_CONFIG)
    for setup in cfg.setups:
        # Must not raise: the YAML golden check depends on every twin existing.
        resolve_twin_path(setup, REPO_ROOT)


def test_resolve_twin_path_names_the_recording_command_when_missing() -> None:
    """A missing twin fails with the command that produces it, not a bare path."""
    with pytest.raises(FileNotFoundError, match="hisim energy-system record"):
        resolve_twin_path(SetupConfig("ghost", "system_setups/nope.py"), REPO_ROOT)


# --------------------------------------------------------------------------- #
# environment metadata
# --------------------------------------------------------------------------- #
def test_config_hash_matches_hashlib(tmp_path: Path) -> None:
    """``config_hash`` matches a direct ``hashlib.sha256`` of the file bytes."""
    data = b'{"setups": []}'
    p = tmp_path / "c.json"
    p.write_bytes(data)
    assert config_hash(p) == hashlib.sha256(data).hexdigest()


def test_environment_metadata_fields(tmp_path: Path) -> None:
    """``environment_metadata`` returns the expected keys with a matching config hash."""
    cfg_path = _write_config(tmp_path, _minimal_config_dict())
    meta = environment_metadata(cfg_path)
    assert set(meta) == {"hisim_commit", "python_version", "platform", "config_sha256", "generated_at"}
    assert meta["config_sha256"] == config_hash(cfg_path)
    assert meta["generated_at"]


# --------------------------------------------------------------------------- #
# run_all with fake run_one
# --------------------------------------------------------------------------- #
def test_run_all_one_result_per_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``run_all`` invokes ``run_one`` once per pair, each with its own result dir."""
    calls: list[tuple[str, str, str]] = []

    def fake_run_one(setup, param, result_directory, _repo_root, mode="python"):  # pylint: disable=unused-argument
        calls.append((setup.id, param.id, result_directory))
        return RunResult(setup.id, param.id, result_directory, kpis={"k": 1.0})

    monkeypatch.setattr("scripts.runner.run_one", fake_run_one)
    results = run_all(_sample_config(), tmp_path, REPO_ROOT, "golden-ref-check")
    assert len(results) == 4
    for _, _, rd in calls:
        assert Path(rd).is_dir()
    assert results[0].kpis == {"k": 1.0}


def test_run_all_yaml_passes_yaml_mode_to_run_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``run_all_yaml`` drives every pair through ``run_one`` with ``mode='yaml'``."""
    modes: list[str] = []

    def fake_run_one(setup, param, result_directory, _repo_root, mode="python"):
        modes.append(mode)
        return RunResult(setup.id, param.id, result_directory, kpis={"k": 1.0})

    monkeypatch.setattr("scripts.runner.run_one", fake_run_one)
    results = run_all_yaml(_sample_config(), tmp_path, REPO_ROOT, "golden-ref-check")
    assert len(results) == 4
    assert set(modes) == {"yaml"}


def test_run_one_captures_error_for_missing_setup(tmp_path: Path) -> None:
    """``run_one`` captures a missing-setup error instead of raising, with empty KPIs."""
    setup = SetupConfig("ghost", "system_setups/does_not_exist.py")
    ps = ParameterSetConfig("p", "one_day_only", 2021, 60, ["COMPUTE_KPIS"])
    result = run_one(setup, ps, str(tmp_path / "out"), REPO_ROOT)
    assert result.error is not None
    assert "FileNotFoundError" in result.error
    assert not result.kpis


@pytest.mark.base
def test_select_pairs_honours_a_week_only_setup() -> None:
    """Catches the runner ignoring a setup's horizons and running the full cartesian product.

    A week-only setup joining the expensive full-year run is exactly the cost the restriction
    exists to spare, and until now nothing on the runner side proved the filter is applied.
    """
    config = GoldenConfig(
        check_subdir="golden-ref-check",
        setups=[SetupConfig("everywhere", "a.py"), SetupConfig("week_only", "b.py", horizons=["week"])],
        parameter_sets=[
            ParameterSetConfig("one_week_60s", "one_week_only", 2021, 60, ["COMPUTE_KPIS"]),
            ParameterSetConfig("full_year_60s", "full_year", 2021, 60, ["COMPUTE_KPIS"]),
        ],
    )

    pairs = {(setup.id, param.id) for setup, param in select_pairs(config)}

    assert pairs == {
        ("everywhere", "one_week_60s"),
        ("everywhere", "full_year_60s"),
        ("week_only", "one_week_60s"),
    }


@pytest.mark.base
def test_load_config_refuses_malformed_horizons(tmp_path: Path) -> None:
    """Catches a config mistake silently dropping a setup from every gate.

    An unknown name is a typo, an empty list means the setup runs nothing, and a bare string
    or number would fail nonsensically far from the config; every one is refused at load with
    the entry named.
    """
    for wrong in (["fortnight"], [], "week", 3):
        raw = _minimal_config_dict()
        raw["setups"][0]["horizons"] = wrong
        path = tmp_path / "config.json"
        path.write_text(json.dumps(raw))
        with pytest.raises(ValueError, match="horizons"):
            load_config(path)


@pytest.mark.base
def test_filter_config_refuses_an_explicitly_requested_excluded_pair() -> None:
    """Catches the CLI silently running nothing for a pair the setup's horizons exclude.

    Asking for a week-only setup under the full-year parameter set names a pair the gate never
    contains; a run that quietly did nothing would read as a pass, so the request is refused
    with the horizons quoted.
    """
    config = GoldenConfig(
        check_subdir="golden-ref-check",
        setups=[SetupConfig("week_only", "b.py", horizons=["week"])],
        parameter_sets=[
            ParameterSetConfig("one_week_60s", "one_week_only", 2021, 60, ["COMPUTE_KPIS"]),
            ParameterSetConfig("full_year_60s", "full_year", 2021, 60, ["COMPUTE_KPIS"]),
        ],
    )

    with pytest.raises(ValueError, match="week_only"):
        filter_config(config, setup_id="week_only", param_id="full_year_60s")

    narrowed = filter_config(config, setup_id="week_only", param_id="one_week_60s")
    assert [setup.id for setup in narrowed.setups] == ["week_only"]


# --------------------------------------------------------------------------- #
# Explicit pair lists (a CI shard) and child-process runs (--jobs)
# --------------------------------------------------------------------------- #
def test_parse_pair_splits_setup_and_param() -> None:
    """A shard token is ``setup:param``; anything else is refused rather than half-parsed."""
    assert parse_pair("s1:p1") == ("s1", "p1")
    for wrong in ("s1", ":p1", "s1:", "s1:p1:x"):
        with pytest.raises(ValueError, match="setup:param"):
            parse_pair(wrong)


def test_an_explicit_pair_list_runs_exactly_those_pairs_in_its_order() -> None:
    """A shard lists its heaviest pair first, and the runner must start it first."""
    config = filter_config(_sample_config(), pairs=[("s2", "p2"), ("s1", "p1")])
    assert [(s.id, p.id) for s, p in select_pairs(config)] == [("s2", "p2"), ("s1", "p1")]


@pytest.mark.parametrize(
    "pairs, message",
    [
        ([("ghost", "p1")], "ghost"),
        ([("s1", "nope")], "nope"),
        ([("s1", "p1"), ("s1", "p1")], "repeats"),
        ([], "at least one"),
    ],
)
def test_a_bad_pair_list_is_refused(pairs: list, message: str) -> None:
    """An unknown id, a repeat or an empty list fails loudly instead of running less than asked."""
    with pytest.raises(ValueError, match=message):
        filter_config(_sample_config(), pairs=pairs)


def test_a_pair_list_cannot_be_combined_with_setup_or_param() -> None:
    """Two selections at once would leave it unclear which one ran."""
    with pytest.raises(ValueError, match="not both"):
        filter_config(_sample_config(), setup_id="s1", pairs=[("s1", "p1")])


def test_a_pair_the_horizons_exclude_is_refused_in_a_list_too() -> None:
    """A shard naming a pair the gate never runs is a mistake, as with --setup/--param."""
    config = GoldenConfig(
        check_subdir="c",
        setups=[SetupConfig("w", "w.py", horizons=["week"])],
        parameter_sets=[ParameterSetConfig("p2", "full_year", 2021, 60, ["COMPUTE_KPIS"])],
    )
    with pytest.raises(ValueError, match="does not run"):
        filter_config(config, pairs=[("w", "p2")])


def test_parallel_run_all_returns_each_child_result_in_pair_order(tmp_path: Path) -> None:
    """Two real children, two at once: each pair's result comes back from its own process, in pair order.

    The setups do not exist, so each child's ``run_one`` reports a ``FileNotFoundError`` without
    simulating anything; what is under test is the round trip, not HiSim.
    """
    config = filter_config(_sample_config(), pairs=[("s2", "p1"), ("s1", "p1")])
    results = run_all(config, tmp_path, REPO_ROOT, "check", jobs=2)

    assert [(r.setup_id, r.parameter_set_id) for r in results] == [("s2", "p1"), ("s1", "p1")]
    for result in results:
        assert result.error is not None and "FileNotFoundError" in result.error
        assert result.duration_s is not None and result.duration_s > 0
    assert (tmp_path / "check" / ChildRuns.WORK_SUBDIR / "s2__p1.log").exists()


def test_a_child_that_dies_is_a_run_error_of_its_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A child killed before reporting (the OOM killer's way) fails its own pair with the log tail, not the run."""
    suicide = "import os, signal; print('dying', flush=True); os.kill(os.getpid(), signal.SIGKILL)"
    monkeypatch.setattr(ChildRuns, "command", classmethod(lambda cls, payload: [sys.executable, "-c", suicide]))
    config = filter_config(_sample_config(), pairs=[("s1", "p1"), ("s2", "p1")])
    results = run_all(config, tmp_path, REPO_ROOT, "check", jobs=2)

    assert len(results) == 2
    for result in results:
        assert result.error is not None
        assert "killed by signal 9" in result.error and "out-of-memory" in result.error
        assert "dying" in result.error


WEEK_60S = ParameterSetConfig("one_week_60s", "one_week_only", 2021, 60, ["COMPUTE_KPIS"])
YEAR_60S = ParameterSetConfig("full_year_60s", "full_year", 2021, 60, ["COMPUTE_KPIS"])


def test_a_child_timeout_is_a_multiple_of_its_recorded_seconds_with_a_minimum() -> None:
    """A full-year pair gets three times its recorded wall time; a short pair gets the minimum."""
    setup = SetupConfig("car", "a.py", seconds={"one_week_60s": 124, "full_year_60s": 690})

    assert ChildRuns.timeout_in_seconds(setup, YEAR_60S, REPO_ROOT) == 2070.0
    assert ChildRuns.timeout_in_seconds(setup, WEEK_60S, REPO_ROOT) == ChildRuns.MINIMAL_TIMEOUT_IN_SECONDS


def test_a_local_lpg_week_pair_gets_the_lpg_year_allowance_on_top() -> None:
    """A week with a local LPG household gets max(3 x recorded, minimum) plus the allowance for its LPG year.

    On a cache miss the pair first computes the household's whole calendar year, which its recorded
    time does not contain; without the allowance CI killed such weeks at 600 s (#1030).
    """
    gas = SetupConfig(
        "household_gas_building_sizer",
        "energy_systems/household_gas_building_sizer.composed.energy_system.yaml",
        seconds={"one_week_60s": 115, "full_year_60s": 397},
    )
    solar = SetupConfig(
        "household_gas_solar_thermal_building_sizer",
        "energy_systems/household_gas_solar_thermal_building_sizer.composed.energy_system.yaml",
        seconds={"one_week_60s": 254, "full_year_60s": 303},
    )

    assert ChildRuns.timeout_in_seconds(gas, WEEK_60S, REPO_ROOT) == (
        ChildRuns.MINIMAL_TIMEOUT_IN_SECONDS + ChildRuns.LPG_YEAR_ALLOWANCE_IN_SECONDS
    )
    assert ChildRuns.timeout_in_seconds(solar, WEEK_60S, REPO_ROOT) == 762.0 + ChildRuns.LPG_YEAR_ALLOWANCE_IN_SECONDS


def test_a_week_without_local_lpg_and_a_local_lpg_full_year_keep_their_limit() -> None:
    """A household from a shipped profile needs no LPG year, and a full year's recorded time already holds it."""
    basic = SetupConfig("basic_household", "energy_systems/basic_household.energy_system.yaml", seconds={"one_week_60s": 17})
    gas = SetupConfig(
        "household_gas_building_sizer",
        "energy_systems/household_gas_building_sizer.composed.energy_system.yaml",
        seconds={"one_week_60s": 115, "full_year_60s": 397},
    )

    assert ChildRuns.timeout_in_seconds(basic, WEEK_60S, REPO_ROOT) == ChildRuns.MINIMAL_TIMEOUT_IN_SECONDS
    assert ChildRuns.timeout_in_seconds(gas, YEAR_60S, REPO_ROOT) == 3 * 397.0


def test_a_run_gives_up_on_the_lpg_service_before_anything_stops_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches a long queue at the service shown as a killed child or a cancelled job instead of the service's own reason.

    The run waits 15 minutes for the service instead of the client's 35. Every child that asks the service has ten minutes
    more than that, its full-year pairs too, and the golden jobs, some of which run their pair in the job's own process,
    have at least as much (``timeout-minutes``; a job without one has GitHub's six hours).
    """
    waits: list[float] = []

    def note_the_wait(*_arguments: Any) -> None:
        """Stand in for the simulation."""
        waits.append(PylpgServiceSource.DEADLINE_IN_SECONDS)
        raise RuntimeError("no simulation")

    monkeypatch.setattr(f"{run_one.__module__}.run_energy_system_file", note_the_wait)
    usual = PylpgServiceSource.DEADLINE_IN_SECONDS
    config = with_lpg_source(load_config(REAL_CONFIG), LpgSourceKind.PYLPG_SERVICE.name)
    gas = next(setup for setup in config.setups if setup.id == "household_gas_building_sizer")
    assert "no simulation" in str(run_one(gas, config.parameter_sets[0], str(tmp_path), REPO_ROOT).error)
    wait = ChildRuns.LPG_YEAR_ALLOWANCE_IN_SECONDS
    assert waits == [wait] == [900.0]
    assert PylpgServiceSource.DEADLINE_IN_SECONDS == usual == 2100.0

    with_a_household = {setup.id for setup in config.setups if setup.runs_local_lpg_household(REPO_ROOT)}
    assert with_a_household
    for setup, parameter_set in select_pairs(config):
        if setup.id in with_a_household:
            assert ChildRuns.timeout_in_seconds(setup, parameter_set, REPO_ROOT) >= wait + ChildRuns.MINIMAL_TIMEOUT_IN_SECONDS
    for name, job in (("golden-check", "golden"), ("golden-year", "golden-year"), ("golden-update", "update")):
        workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / f"{name}.yml").read_text(encoding="utf-8"))
        assert workflow["jobs"][job].get("timeout-minutes", 360) * 60 >= wait + ChildRuns.MINIMAL_TIMEOUT_IN_SECONDS, name


def test_every_golden_setup_with_a_local_lpg_household_is_recognised() -> None:
    """The recorded energy systems name a local LPG household exactly where the setups ask for one.

    The runner reads the household's data source from the recorded twin; a twin that lost the
    setting, or a setup reading it from somewhere new, would quietly drop the allowance.
    """
    recognised = {setup.id for setup in load_config(REAL_CONFIG).setups if setup.runs_local_lpg_household(REPO_ROOT)}
    asked_for = {
        setup.id
        for setup in load_config(REAL_CONFIG).setups
        if "USE_COMPUTED_PROFILE" in (REPO_ROOT / setup.path).read_text(encoding="utf-8")
    }

    assert recognised == asked_for
    assert "household_gas_building_sizer" in recognised and "basic_household" not in recognised


def test_a_child_that_hangs_is_killed_and_fails_its_pair_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """A child past its timeout is killed and becomes a run error naming its pair, not a hung CI job.

    The error's last line is printed as the child ends, for a job that is cancelled before the report.
    """
    hang = "import time; print('hanging', flush=True); time.sleep(60)"
    monkeypatch.setattr(ChildRuns, "command", classmethod(lambda cls, payload: [sys.executable, "-c", hang]))
    monkeypatch.setattr(ChildRuns, "MINIMAL_TIMEOUT_IN_SECONDS", 2.0)
    monkeypatch.setattr(ChildRuns, "TIMEOUT_TO_RECORDED_SECONDS_RATIO", 0.0)
    config = filter_config(_sample_config(), pairs=[("s1", "p1"), ("s2", "p1")])
    results = run_all(config, tmp_path, REPO_ROOT, "check", jobs=2)

    assert capsys.readouterr().out.splitlines().count("      hanging") == 2
    assert [(r.setup_id, r.parameter_set_id) for r in results] == [("s1", "p1"), ("s2", "p1")]
    for result in results:
        assert result.error is not None
        assert "ran longer than its timeout of 2 s" in result.error
        assert f"recorded for {result.setup_id} / p1 in golden_config.json" in result.error
        assert "hanging" in result.error
        assert result.duration_s is not None and result.duration_s < 30


@pytest.mark.skipif(not ChildRuns.KILLS_PROCESS_GROUP, reason="needs POSIX process groups")
def test_a_child_that_hangs_is_killed_with_the_processes_it_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A timed-out child's own children (an LPG binary in CI) die with it instead of running on as orphans."""
    pid_directory = tmp_path / "grandchildren"
    pid_directory.mkdir()
    grandchild = "import time; time.sleep(60)"
    hang = (
        "import os, subprocess, sys, time; "
        f"p = subprocess.Popen([sys.executable, '-c', {grandchild!r}]); "
        f"open(os.path.join({str(pid_directory)!r}, str(p.pid)), 'w').close(); "
        "print('hanging', flush=True); time.sleep(60)"
    )
    monkeypatch.setattr(ChildRuns, "command", classmethod(lambda cls, payload: [sys.executable, "-c", hang]))
    monkeypatch.setattr(ChildRuns, "MINIMAL_TIMEOUT_IN_SECONDS", 3.0)
    monkeypatch.setattr(ChildRuns, "TIMEOUT_TO_RECORDED_SECONDS_RATIO", 0.0)
    config = filter_config(_sample_config(), pairs=[("s1", "p1"), ("s2", "p1")])
    results = run_all(config, tmp_path, REPO_ROOT, "check", jobs=2)  # one job would run the pairs in-process

    assert all(r.error is not None and "ran longer than its timeout" in r.error for r in results)
    grandchild_pids = [int(path.name) for path in pid_directory.iterdir()]
    assert len(grandchild_pids) == 2
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and any(_process_is_running(pid) for pid in grandchild_pids):
        time.sleep(0.1)
    assert not any(_process_is_running(pid) for pid in grandchild_pids)


def _process_is_running(pid: int) -> bool:
    """Return whether a process with this id runs and is not a zombie waiting to be reaped.

    The killed grandchild's parent is gone, so init reaps it; until then it is a zombie, which
    ``os.kill(pid, 0)`` still finds. ``/proc/<pid>/stat`` tells the two apart where it exists.
    """
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists():
        try:
            return stat.read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] != "Z"
        except (OSError, IndexError):
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_run_modes_runs_each_pair_in_every_mode_side_by_side(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pair's Python run and its YAML twin are queued next to each other, each in its mode's own directory.

    Catches the pool running all Python pairs before any twin (a shard would then take its
    longest pair twice over) and two modes sharing a result directory, where one could read the
    other's ``all_kpis.json``.
    """
    calls: list[tuple[str, str, str]] = []

    def fake_run_one(setup, param, result_directory, _repo_root, mode="python"):
        calls.append((setup.id, mode, result_directory))
        return RunResult(setup.id, param.id, result_directory, kpis={"mode": mode})

    monkeypatch.setattr("scripts.runner.run_one", fake_run_one)
    config = filter_config(_sample_config(), pairs=[("s2", "p1"), ("s1", "p1")])
    results = run_modes(config, tmp_path, REPO_ROOT, {"python": "check", "yaml": "check-yaml"})

    assert [(setup_id, mode) for setup_id, mode, _ in calls] == [
        ("s2", "python"), ("s2", "yaml"), ("s1", "python"), ("s1", "yaml"),
    ]
    assert {Path(rd).parts[-3] for _, mode, rd in calls if mode == "yaml"} == {"check-yaml"}
    assert [r.setup_id for r in results["yaml"]] == ["s2", "s1"]
    assert all(r.kpis == {"mode": "python"} for r in results["python"])


def test_both_modes_share_one_pool_of_children(tmp_path: Path) -> None:
    """Two real children at once, one per mode, each result filed under its own mode."""
    config = filter_config(_sample_config(), pairs=[("s1", "p1")])
    results = run_modes(config, tmp_path, REPO_ROOT, {"python": "check", "yaml": "check-yaml"}, jobs=2)

    assert [len(results["python"]), len(results["yaml"])] == [1, 1]
    assert "resolve_setup_path" in (results["python"][0].error or "")
    assert "resolve_twin_path" in (results["yaml"][0].error or "")
    assert (tmp_path / "check-yaml" / ChildRuns.WORK_SUBDIR / "s1__p1.log").exists()


def test_a_relative_results_root_reaches_the_child_as_an_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child runs in the repository root, so a relative results root must not be passed to it as is.

    Catches the child writing its result file relative to its own working directory (or failing to),
    which turned every pair of a ``--results-root <relative>`` run into a run error.
    """
    monkeypatch.chdir(tmp_path)
    config = filter_config(_sample_config(), pairs=[("s1", "p1")])
    results = run_all(config, Path("relative"), REPO_ROOT, "check", jobs=2)

    assert "FileNotFoundError" in (results[0].error or ""), results[0].error
    assert "without reporting a result" not in (results[0].error or "")


def test_run_modes_runs_the_composed_file_only_for_a_setup_that_has_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the composed mode running a setup without a composed file, which could only fail as a run error.

    The heat-pump sizer has an entry in the composed-twin table and runs in all three modes; the other setup runs
    in Python mode only, and ``golden_check.py`` lists it as skipped in the composed report.
    """
    calls: list[tuple[str, str]] = []

    def fake_run_one(setup, param, result_directory, _repo_root, mode="python"):
        calls.append((setup.id, mode))
        return RunResult(setup.id, param.id, result_directory, kpis={})

    monkeypatch.setattr("scripts.runner.run_one", fake_run_one)
    config = GoldenConfig(
        check_subdir="check",
        setups=[
            SetupConfig("household_heatpump_building_sizer", "system_setups/household_heatpump_building_sizer.py"),
            SetupConfig("s1", "a.py"),
        ],
        parameter_sets=[ParameterSetConfig("p1", "one_week_only", 2021, 60, ["COMPUTE_KPIS"])],
    )
    results = run_modes(config, tmp_path, REPO_ROOT, {"python": "check", "composed": "check-composed"})

    assert calls == [
        ("household_heatpump_building_sizer", "python"),
        ("household_heatpump_building_sizer", "composed"),
        ("s1", "python"),
    ]
    assert [r.setup_id for r in results["composed"]] == ["household_heatpump_building_sizer"]


def test_a_setup_that_is_an_energy_system_file_runs_once_whatever_the_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a composed house of the config simulated a second time as its own twin, minutes for the same numbers."""
    calls: list[str] = []

    def fake_run_one(setup, param, result_directory, _repo_root, mode="python"):
        calls.append(mode)
        return RunResult(setup.id, param.id, result_directory, kpis={})

    monkeypatch.setattr("scripts.runner.run_one", fake_run_one)
    stem = "household_heatpump_building_sizer"
    config = GoldenConfig(
        check_subdir="check",
        setups=[SetupConfig(stem, f"energy_systems/{stem}.composed.energy_system.yaml")],
        parameter_sets=[ParameterSetConfig("p1", "one_week_only", 2021, 60, ["COMPUTE_KPIS"])],
    )
    run_modes(config, tmp_path, REPO_ROOT, {mode: f"check-{mode}" for mode in ("python", "yaml", "composed")})
    assert calls == ["python"]


def test_the_kpis_of_a_composed_house_get_the_plain_names_of_its_golden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a composed house of the config compared under its members' addresses, which no golden reference has.

    Example: the energy manager's rank of the heat pump is written by the run for ``control-EMS`` and quotes
    ``heating_HeatPump``; its golden reference has ``L2EMSElectricityController`` and ``MoreAdvancedHeatPumpHPLib``.
    """
    stem, tag = "household_heatpump_building_sizer", "Energy Management System"
    result_directory = tmp_path / stem
    result_directory.mkdir()

    def write_one_kpi(_path: Path, _params: Any) -> None:
        name = "Priority for ElectricalInputPowerSHFromheating_HeatPump"
        source = {
            "name": "control-EMS", "import": "control", "instance": None, "path": [{"import": "control", "instance": None}], "member": "EMS",
            "assembly": "control/ems_self_consumption",
        }
        entry = {"name": name, "unit": "-", "value": 2.0, "tag": tag, "source": source}
        (result_directory / "all_kpis.json").write_text(json.dumps({"BUI1": {tag: {f"{name} (control-EMS)": entry}}}))

    monkeypatch.setattr("scripts.runner.run_energy_system_file", write_one_kpi)
    result = run_one(
        SetupConfig(stem, f"energy_systems/{stem}.composed.energy_system.yaml"),
        ParameterSetConfig("p1", "one_week_only", 2021, 60, ["COMPUTE_KPIS"]),
        str(result_directory),
        REPO_ROOT,
    )

    assert result.error is None, result.error
    assert list(result.kpis) == [
        f"BUI1.{tag}.Priority for ElectricalInputPowerSHFromMoreAdvancedHeatPumpHPLib (L2EMSElectricityController)"
    ]


def test_resolve_composed_path_finds_the_heat_pump_file() -> None:
    """The heat-pump sizer's composed file is found beside its twin, with its rename map."""
    setup = SetupConfig("household_heatpump_building_sizer", "system_setups/household_heatpump_building_sizer.py")
    path, twin = resolve_composed_path(setup, REPO_ROOT)
    assert path == REPO_ROOT / "energy_systems" / "household_heatpump_building_sizer.composed.energy_system.yaml"
    assert twin.rename["heating-HeatPump"] == "MoreAdvancedHeatPumpHPLib"
    with pytest.raises(KeyError, match="no composed file"):
        resolve_composed_path(SetupConfig("s1", "a.py"), REPO_ROOT)


def test_read_layout_faults_lists_each_fault_and_each_overlap_and_nothing_without_the_file(tmp_path: Path) -> None:
    """A run's ``energy_sankeys/overall.layout_error.json`` becomes one line per fault and overlap; no file, no fault."""
    assert read_layout_faults(tmp_path) == []
    (tmp_path / "energy_sankeys").mkdir()
    (tmp_path / "energy_sankeys" / "overall.layout_error.json").write_text(
        json.dumps({"faults": ["overlap: 1 overlaps left"], "overlaps": ["label a <> b"]}), encoding="utf-8"
    )
    assert read_layout_faults(tmp_path) == ["overlap: 1 overlaps left", "overlap left: label a <> b"]


def test_a_run_result_with_layout_faults_survives_the_child_file() -> None:
    """The child writes its ``RunResult`` as JSON and the parent reads it back; the layout faults travel with it."""
    result = RunResult("setup_a", "one_week_60s", "rd", kpis={}, layout_faults=["layout: no route"])
    assert RunResult(**json.loads(json.dumps(asdict(result)))) == result
