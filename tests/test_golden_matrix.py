"""Unit tests for ``scripts/golden_matrix.py`` — the CI matrix emitter.

``build_matrix`` is stdlib-only and reads a plain config dict, so most tests
need neither HiSim nor the committed config on disk. Two tests load the real
``golden_config.json`` to confirm the emitter agrees with the shipped config.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar

import pytest

from hisim.energy_system.assemblies.twins import COMPOSED_TWINS
from scripts.golden_matrix import (
    DEFAULT_PAIR_SECONDS,
    HORIZON_FACTORIES,
    PAIRS_AT_ONCE,
    PackedParameterSets,
    _pack,
    _weighted,
    build_matrix,
    build_runs,
    build_shards,
    composed_setups,
    main,
    pair_seconds,
)

pytestmark = pytest.mark.base

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_CONFIG = REPO_ROOT / "scripts" / "golden_config.json"


class ShippedConfig:
    """What a reviewer has to see change when ``golden_config.json`` covers less."""

    #: The setups that run only some parameter sets, with those they run. The heat-pump house without battery and energy
    #: manager differs from ``household_heatpump_building_sizer`` in its wiring, which a January week shows.
    RESTRICTED_SETUPS: ClassVar[dict[str, list[str]]] = {
        "household_heatpump_without_energy_manager": ["one_week_60s"],
    }


def _config() -> dict:
    return {
        "setups": [{"id": "s1", "path": "x"}, {"id": "s2", "path": "y"}],
        "parameter_sets": [
            {"id": "one_week_60s", "factory": "one_week_only"},
            {"id": "full_year_60s", "factory": "full_year"},
        ],
    }


def test_build_matrix_all_pairs() -> None:
    """With no horizon filter the matrix is the full setup x param cartesian product."""
    matrix = build_matrix(_config())
    assert matrix == {
        "include": [
            {"setup": "s1", "param": "one_week_60s"},
            {"setup": "s1", "param": "full_year_60s"},
            {"setup": "s2", "param": "one_week_60s"},
            {"setup": "s2", "param": "full_year_60s"},
        ]
    }


def test_build_matrix_horizon_week() -> None:
    """The ``week`` horizon keeps only week-factory parameter sets."""
    matrix = build_matrix(_config(), horizon="week")
    assert matrix == {
        "include": [
            {"setup": "s1", "param": "one_week_60s"},
            {"setup": "s2", "param": "one_week_60s"},
        ]
    }


def test_build_matrix_horizon_year() -> None:
    """The ``year`` horizon keeps only full-year parameter sets."""
    matrix = build_matrix(_config(), horizon="year")
    assert [e["param"] for e in matrix["include"]] == ["full_year_60s", "full_year_60s"]


def test_build_matrix_unknown_horizon_raises() -> None:
    """An unrecognised horizon name raises ``ValueError``."""
    with pytest.raises(ValueError, match="horizon"):
        build_matrix(_config(), horizon="fortnight")


def test_horizon_factories_cover_config_factories() -> None:
    """Every factory used by the real config maps to a known horizon."""
    config = json.loads(REAL_CONFIG.read_text())
    used = {p["factory"] for p in config["parameter_sets"]}
    assert used <= set(HORIZON_FACTORIES.values())


def test_build_matrix_real_config_expands_to_the_pairs_the_setups_allow() -> None:
    """The shipped config expands to one pair per (setup, parameter_set) the setup's entry permits.

    The expected counts are hand-written truths about the shipped config: twenty-three entries run every parameter set, and
    the one of :data:`ShippedConfig.RESTRICTED_SETUPS` runs the January week at 60 s alone.
    The January week, the October week and the year each run at 60 s and at 900 s (hisim-repo-cleanup-o6a.35), so those horizons
    hold two pairs per unrestricted entry — rather than re-derived through the very predicate under test, which would
    reproduce any logic error on both sides of the assertion. A new setup joining the config moves
    these literals on purpose: the reviewer of that change should see the gate grow.
    """
    config = json.loads(REAL_CONFIG.read_text())

    assert len(config["setups"]) == 24
    assert len(build_matrix(config, horizon="week")["include"]) == 47
    assert len(build_matrix(config, horizon="july_week")["include"]) == 23
    assert len(build_matrix(config, horizon="october_week")["include"]) == 46
    assert len(build_matrix(config, horizon="year")["include"]) == 46
    assert len(build_matrix(config)["include"]) == 162


@pytest.mark.parametrize("horizon", ["july_week", "october_week"])
def test_every_shipped_setup_runs_the_july_and_the_october_week(horizon: str) -> None:
    """Catches a setup slipping out of the July or the October week pairs.

    The July pairs bless the first true July references (hisim-midyear-windows-9g2.8). The last setup kept out of them,
    ``electrolyzer_with_renewables``, reads its wind profile's time column since hisim-xgzf; every profile
    owner now reads July, so only :data:`ShippedConfig.RESTRICTED_SETUPS` stay out.
    """
    config = json.loads(REAL_CONFIG.read_text())
    setups_of_the_week = {pair["setup"] for pair in build_matrix(config, horizon=horizon)["include"]}

    assert setups_of_the_week == {setup["id"] for setup in config["setups"]} - set(ShippedConfig.RESTRICTED_SETUPS)


def test_only_the_listed_setups_are_restricted() -> None:
    """Catches a setup losing runs of the gate without a line in :data:`ShippedConfig.RESTRICTED_SETUPS`, or a restriction being widened."""
    config = json.loads(REAL_CONFIG.read_text())

    assert {setup["id"]: setup["parameter_sets"] for setup in config["setups"] if "parameter_sets" in setup} == ShippedConfig.RESTRICTED_SETUPS


def test_every_shipped_setup_has_a_weighted_full_year_golden() -> None:
    """Every unrestricted setup of the shipped config runs the full year, with a full-year weight at least its week's.

    Catches a setup slipping back to the week alone (owner decision 2026-10-11: every system setup
    has a full-year golden, because the first week of January never runs a solar collector's pump),
    and a full-year weight below the week's of the same step length, which no measurement gives. Both
    step lengths are held to it, 60 s and 900 s; that every pair has a weight at all is
    :func:`test_every_shipped_pair_has_a_measured_weight`. The setups of :data:`ShippedConfig.RESTRICTED_SETUPS` are excused.
    """
    config = json.loads(REAL_CONFIG.read_text())
    year_runners = [s for s in config["setups"] if s["id"] not in ShippedConfig.RESTRICTED_SETUPS]
    year_sets = [p for p in config["parameter_sets"] if p["factory"] == "full_year"]
    week_set_of_step = {p["seconds_per_timestep"]: p["id"] for p in config["parameter_sets"] if p["factory"] == "one_week_only"}

    year_setups = {pair["setup"] for pair in build_matrix(config, horizon="year")["include"]}
    lighter_than_their_week = [
        (s["id"], p["id"]) for s in year_runners for p in year_sets
        if s.get("seconds", {}).get(p["id"], 0) < s.get("seconds", {}).get(week_set_of_step[p["seconds_per_timestep"]], 0)
    ]

    assert {p["id"] for p in year_sets} == {"full_year_60s", "full_year_900s"}
    assert year_setups == {s["id"] for s in year_runners}
    assert not lighter_than_their_week, f"full-year weight below the week's: {lighter_than_their_week}"


def test_every_shipped_pair_has_a_measured_weight() -> None:
    """Every pair of the shipped config carries its measured ``seconds``, at 60 s and at 900 s alike.

    Catches a pair weighing the 120 s default: the 900 s pairs run a few seconds to a few minutes, the 60 s
    full-year pairs up to twelve minutes, so a defaulted weight misplaces a pair in the shard balance and
    sets the timeout of its child (``ChildRuns.timeout_in_seconds``) from a guess.
    """
    config = json.loads(REAL_CONFIG.read_text())
    setups = {setup["id"]: setup for setup in config["setups"]}

    unweighted = [
        (pair["setup"], pair["param"])
        for pair in build_matrix(config)["include"]
        if pair["param"] not in setups[pair["setup"]].get("seconds", {})
    ]

    assert not unweighted, f"pairs without a measured weight: {unweighted}"


def test_every_step_length_runs_in_the_week_tier_and_the_year_tier() -> None:
    """The January week, the October week and the full year each run at 60 s and at RenoVisor's 900 s (hisim-repo-cleanup-o6a.35).

    The tiers pick their parameter sets by factory, so a 900 s set dropped from the config, or given another
    window, would shrink a tier without anything failing. The part-load rules and the start-of-step nodes act
    only above 600 s, so without the 900 s sets nothing pins their results.
    """
    config = json.loads(REAL_CONFIG.read_text())

    steps_by_factory = {
        factory: sorted(p["seconds_per_timestep"] for p in config["parameter_sets"] if p["factory"] == factory)
        for factory in ("one_week_only", "one_week_july", "one_week_october", "full_year")
    }

    assert steps_by_factory == {
        "one_week_only": [60, 900], "one_week_july": [60], "one_week_october": [60, 900], "full_year": [60, 900],
    }


def test_every_system_setup_is_in_the_golden_config() -> None:
    """Every top-level ``energy_systems/*.energy_system.yaml`` (outside explicit examples) is in the shipped config.

    Catches a new energy system joining ``energy_systems/`` without a golden: the gate would never
    notice a change to it.
    """
    unconfigured_examples = frozenset({"energy_systems/two_electric_cars.energy_system.yaml"})
    config = json.loads(REAL_CONFIG.read_text())
    configured = {Path(s["path"]).as_posix() for s in config["setups"]}
    shipped = {
        path.relative_to(REPO_ROOT).as_posix()
        for path in (REPO_ROOT / "energy_systems").glob("*.energy_system.yaml")
    } - unconfigured_examples

    assert shipped - configured == set()


def test_a_malformed_parameter_sets_value_fails_the_matrix_loudly() -> None:
    """Catches a config mistake silently shrinking the gate instead of failing the discover job.

    An empty list would make a setup participate in nothing — it vanishes from every matrix with
    nothing red anywhere — a bare string would be read letter by letter, and a misspelt id would leave
    out the run it was meant for. Each is refused with the setup named.
    """
    malformed: tuple = ([], "one_week_60s", 3, ["one_week_60"])
    for wrong in malformed:
        config = _config()
        config["setups"][0]["parameter_sets"] = wrong
        with pytest.raises(ValueError, match="setup 's1'"):
            build_matrix(config)


def test_a_parameter_set_factory_outside_the_vocabulary_is_refused() -> None:
    """Catches a parameter set no CI tier would run: its factory belongs to no horizon, and the tiers select by horizon.

    ``three_months_only`` is the example: a factory of ``SimulationParameters`` that no horizon names.
    """
    config = _config()
    config["parameter_sets"].append({"id": "three_months_60s", "factory": "three_months_only"})

    with pytest.raises(ValueError, match="three_months_only"):
        build_matrix(config)


def test_the_matrix_and_the_runner_select_the_same_pairs() -> None:
    """Catches the CI matrix emitter and the runner gating two different fleets.

    The participation rule lives once in the shared vocabulary, and this is the proof it stays
    that way: the pairs CI fans out over the shipped config and the pairs a local run selects
    must be the identical set, or a one-sided edit has split the gate.
    """
    from scripts.runner import load_config, select_pairs

    emitted = {(pair["setup"], pair["param"]) for pair in build_matrix(json.loads(REAL_CONFIG.read_text()))["include"]}
    selected = {(setup.id, param.id) for setup, param in select_pairs(load_config(REAL_CONFIG))}

    assert emitted == selected


def test_a_setup_restricted_to_the_week_never_enters_the_year_matrix() -> None:
    """The ``parameter_sets`` restriction keeps a week-only setup out of the full-year matrix.

    Catches: the restriction being read but not applied, which would run a setup with a parameter set its
    config entry excludes.
    """
    config = _config()
    config["setups"][1]["parameter_sets"] = ["one_week_60s"]

    year_setups = {pair["setup"] for pair in build_matrix(config, horizon="year")["include"]}
    week_setups = {pair["setup"] for pair in build_matrix(config, horizon="week")["include"]}

    assert year_setups == {"s1"}
    assert week_setups == {"s1", "s2"}


# --------------------------------------------------------------------------- #
# --shards: the cells the golden workflows fan out over
# --------------------------------------------------------------------------- #
def _weighted_config() -> dict:
    """Six week setups with measured seconds (one unmeasured), two of them also run the year."""
    weights = {"heavy": 250, "big": 240, "mid1": 120, "mid2": 110, "small": 20}
    setups: list[dict[str, Any]] = [
        {"id": sid, "path": "x", "seconds": {"one_week_60s": s}, "parameter_sets": ["one_week_60s"]} for sid, s in weights.items()
    ]
    setups.append({"id": "unmeasured", "path": "x", "parameter_sets": ["one_week_60s"]})
    del setups[0]["parameter_sets"]
    setups[0]["seconds"] = {"one_week_60s": 250, "full_year_60s": 470}
    del setups[1]["parameter_sets"]
    return {
        "setups": setups,
        "parameter_sets": [
            {"id": "one_week_60s", "factory": "one_week_only"},
            {"id": "full_year_60s", "factory": "full_year"},
        ],
    }


def _pairs_of(cell: dict) -> list[tuple[str, str]]:
    return [tuple(token.split(":")) for token in cell["pairs"].split()]  # type: ignore[misc]


def test_shards_cover_every_pair_exactly_once_and_never_mix_horizons() -> None:
    """Catches a shard dropping or duplicating a pair, which would shrink or double the gate silently."""
    config = _weighted_config()
    cells = build_shards(config, 2)["include"]

    emitted = [pair for cell in cells for pair in _pairs_of(cell)]
    expected = [(p["setup"], p["param"]) for p in build_matrix(config)["include"]]
    assert sorted(emitted) == sorted(expected)
    assert len(emitted) == len(set(emitted))
    for cell in cells:
        params = {param for _, param in _pairs_of(cell)}
        assert len(params) == 1
        assert cell["name"].startswith(cell["horizon"] + "-")
        assert cell["count"] == len(_pairs_of(cell))


def test_shards_run_as_many_pairs_at_once_as_the_horizon_memory_allows() -> None:
    """A week shard runs four pairs at once, a full-year shard two (about 6 GiB each on a 16 GB runner)."""
    cells = build_shards(_weighted_config(), 3)["include"]
    assert {cell["horizon"]: cell["jobs"] for cell in cells} == {"week": 4, "year": 2}
    assert PAIRS_AT_ONCE["week"] == PAIRS_AT_ONCE["july_week"] == PAIRS_AT_ONCE["october_week"] == 4 and PAIRS_AT_ONCE["year"] == 2


def test_shards_separate_the_heaviest_pairs_and_list_them_first() -> None:
    """The two longest week pairs land in different shards, each shard starting with its heaviest.

    Catches the balance ignoring the weights (both long pairs in one shard would double its wall
    time) and a shard listing a short pair first, which would start the long one last.
    """
    week = [cell for cell in build_shards(_weighted_config(), 2)["include"] if cell["horizon"] == "week"]
    firsts = {_pairs_of(cell)[0][0] for cell in week}
    assert firsts == {"heavy", "big"}
    assert {cell["seconds"] for cell in week} == {250, 240}


def test_a_pair_without_measured_seconds_weighs_the_default() -> None:
    """A new setup needs no measurement to join a shard; a measured one weighs its seconds."""
    assert pair_seconds({"id": "s"}, "one_week_60s") == DEFAULT_PAIR_SECONDS
    assert pair_seconds({"id": "s", "seconds": {"one_week_60s": 7}}, "one_week_60s") == 7


def test_more_shards_than_pairs_gives_no_empty_shard() -> None:
    """An empty shard would still pay a container start for nothing, and pass vacuously."""
    cells = build_shards(_weighted_config(), 10)["include"]
    assert all(cell["count"] >= 1 for cell in cells)
    assert len([cell for cell in cells if cell["horizon"] == "year"]) == 2


@pytest.mark.parametrize(
    "seconds, message",
    [
        ({"one_week_60s": 0}, "positive"),
        ([60], "positive"),
        ({"one_week_60s": True}, "positive"),
        ({"typo_60s": 60}, "typo_60s"),
    ],
)
def test_a_malformed_weight_is_refused(seconds: object, message: str) -> None:
    """A typo'd weight fails the discover job instead of silently weighing the default."""
    config = _weighted_config()
    config["setups"][2]["seconds"] = seconds
    with pytest.raises(ValueError, match=message):
        build_shards(config, 2)


def test_zero_shards_is_refused() -> None:
    """Zero shards would emit an empty matrix: a gate that runs nothing and stays green."""
    with pytest.raises(ValueError, match="shards"):
        build_shards(_weighted_config(), 0)


def test_the_shipped_config_shards_into_the_workflows_jobs() -> None:
    """The workflows' own calls: 47 week pairs (60 s and 900 s) in four shards, 46 full-year pairs in five.

    golden-check cuts the week into four shards with the YAML twins and the composed files
    counted (``--with-yaml --with-composed``), the year into five shards with the composed files
    counted. Catches a shard holding no pair, which would start a runner for nothing.
    """
    config = json.loads(REAL_CONFIG.read_text())
    composed = composed_setups(config, REPO_ROOT)
    week = build_shards(config, 4, horizon="week", with_yaml=True, composed=composed)["include"]
    year = build_shards(config, 5, horizon="year", composed=composed)["include"]
    assert len(week) == 4 and sum(cell["count"] for cell in week) == 47
    assert len(year) == 5 and sum(cell["count"] for cell in year) == 46
    assert all(cell["count"] > 0 for cell in [*week, *year])


def test_the_shipped_config_gives_the_bless_a_job_per_year_pair_and_four_week_shards() -> None:
    """The bless's call (golden-update.yml, ``--shards 4 --one-pair-per-job year``): 23 + 4 + 4 + 4 + 4 jobs.

    Every Python pair of the four horizons is blessed exactly once: each 60 s full-year pair in a job
    of its own running only it (``jobs`` 1), the 900 s full-year pairs in the four shards their
    ``pack_into_shards`` names, the January week pairs of both step lengths in four shards, the July
    week pairs and the October week pairs in four shards each. Catches a pair the bless would no longer regenerate, which
    would leave its golden stale without anyone noticing.
    """
    config = json.loads(REAL_CONFIG.read_text())
    cells = build_shards(config, 4, one_pair_per_job=frozenset({"year"}))["include"]
    year = [cell for cell in cells if cell["horizon"] == "year" and cell["count"] == 1]
    packed = [cell for cell in cells if cell["name"].startswith("year-full_year_900s-")]
    week = [cell for cell in cells if cell["horizon"] == "week"]
    july_week = [cell for cell in cells if cell["horizon"] == "july_week"]
    october_week = [cell for cell in cells if cell["horizon"] == "october_week"]
    assert len(year) == 23 and all(cell["jobs"] == 1 and cell["pairs"].endswith(":full_year_60s") for cell in year)
    assert len(packed) == 4 and sum(cell["count"] for cell in packed) == 23
    assert all(cell["jobs"] == PAIRS_AT_ONCE["year"] for cell in packed)
    assert len(cells) == 39
    assert len(week) == 4 and sum(cell["count"] for cell in week) == 47
    assert len(july_week) == 4 and sum(cell["count"] for cell in july_week) == 23
    assert len(october_week) == 4 and sum(cell["count"] for cell in october_week) == 46
    emitted = sorted(pair for cell in cells for pair in _pairs_of(cell))
    assert emitted == sorted((p["setup"], p["param"]) for p in build_matrix(config)["include"])
    assert len(emitted) == 162


def test_one_pair_per_job_gives_each_pair_of_the_horizon_a_cell_first_and_shards_the_rest() -> None:
    """A horizon named in ``one_pair_per_job`` gets a cell per pair, heaviest first, ahead of the shards.

    Catches a pair of that horizon dropped or doubled, a cell running more pairs at once than it has
    runs (``jobs``), names that collide (the bless names its artifacts after them, and a collision
    would make one upload overwrite another's file), and the other horizons' shards changing.
    """
    config = _weighted_config()
    cells = build_shards(config, 2, one_pair_per_job=frozenset({"year"}), composed=frozenset({"heavy"}))["include"]
    assert [(cell["horizon"], cell["pairs"], cell["jobs"], cell["seconds"]) for cell in cells[:2]] == [
        ("year", "heavy:full_year_60s", 2, 470),
        ("year", "big:full_year_60s", 1, DEFAULT_PAIR_SECONDS),
    ]
    assert all(cell["count"] == 1 for cell in cells[:2])
    week = build_shards(config, 2, horizon="week", composed=frozenset({"heavy"}))["include"]
    assert cells[2:] == week
    assert len({cell["name"] for cell in cells}) == len(cells)


def test_one_pair_per_job_refuses_an_unknown_horizon_and_a_call_without_shards() -> None:
    """A typo'd horizon would silently shard what was meant to run alone; without --shards it would do nothing."""
    with pytest.raises(ValueError, match="Unknown horizons"):
        build_shards(_weighted_config(), 2, one_pair_per_job=frozenset({"years"}))
    with pytest.raises(SystemExit):
        main(["--runs", "--one-pair-per-job", "year"])


def test_runs_give_every_run_a_cell_of_its_own_heaviest_first() -> None:
    """golden-year's matrix: one cell per (pair, mode), each pair's Python run and its composed run where it has one.

    Catches a run dropped or doubled (a gate covering less, or paying a runner twice) and an order that would queue
    the longest run last.
    """
    config = _weighted_config()
    cells = build_runs(config, horizon="year", composed=frozenset({"heavy"}))["include"]
    assert [(cell["setup"], cell["mode"], cell["seconds"]) for cell in cells] == [
        ("heavy", "python", 470),
        ("heavy", "composed", 470),
        ("big", "python", DEFAULT_PAIR_SECONDS),
    ]
    assert all(cell["pair"] == f"{cell['setup']}:{cell['param']}" for cell in cells)
    assert len({cell["name"] for cell in cells}) == len(cells)
    week = build_runs(config, horizon="week", with_yaml=True)["include"]
    week_pairs = build_matrix(config, horizon="week")["include"]
    expected = sorted((pair["setup"], mode) for pair in week_pairs for mode in ("python", "yaml"))
    assert sorted((cell["setup"], cell["mode"]) for cell in week) == expected
    assert [cell["seconds"] for cell in week] == sorted((cell["seconds"] for cell in week), reverse=True)


def test_the_shipped_config_gives_golden_year_one_job_per_run() -> None:
    """The year tier's call: a job per 60 s full-year run, Python and composed, and the 900 s years packed into four shards.

    Catches a 60 s run dropped or doubled, a 900 s pair missing from the shards or in two of them, and a shard that
    would not run the composed files of its pairs. 23 run jobs and 4 shards: 27 jobs.
    """
    config = json.loads(REAL_CONFIG.read_text())
    composed = composed_setups(config, REPO_ROOT)
    year_setups = sorted(setup["id"] for setup in config["setups"] if setup["id"] not in ShippedConfig.RESTRICTED_SETUPS)
    cells = build_runs(config, horizon="year", composed=composed)["include"]
    runs = [cell for cell in cells if "mode" in cell]
    shards = [cell for cell in cells if "mode" not in cell]

    assert sorted(cell["setup"] for cell in runs if cell["mode"] == "python") == year_setups
    assert {cell["setup"] for cell in runs if cell["mode"] == "composed"} == set(composed)
    assert all(cell["param"] == "full_year_60s" and cell["jobs"] == 1 for cell in runs)
    assert len(shards) == 4
    expected_shard_modes = "python composed" if composed else "python"
    assert all(cell["modes"] == expected_shard_modes and cell["jobs"] == PAIRS_AT_ONCE["year"] for cell in shards)
    in_shards = sorted(pair for cell in shards for pair in _pairs_of(cell))
    assert in_shards == [(setup, "full_year_900s") for setup in year_setups]
    assert len(cells) == 23 + len(composed) + 4


def test_the_shipped_config_packs_the_900_s_years_and_nothing_else() -> None:
    """``full_year_900s`` is the one parameter set packed into shards, into four (owner decision 2026-10-26).

    Catches the key slipping onto a 60 s set, whose year runs take up to twelve minutes and keep a job each, and
    the 900 s years falling back to one job per run, 23 jobs that each simulate about a minute.
    """
    config = json.loads(REAL_CONFIG.read_text())
    assert PackedParameterSets.shard_counts(config) == {"full_year_900s": 4}


def test_shard_counts_reads_the_key_of_every_set_that_carries_it() -> None:
    """A set without the key is not packed; one with it gives its count, in config order."""
    config = {"parameter_sets": [{"id": "a"}, {"id": "b", "pack_into_shards": 3}, {"id": "c", "pack_into_shards": 1}]}
    assert PackedParameterSets.shard_counts(config) == {"b": 3, "c": 1}
    assert not PackedParameterSets.shard_counts({"parameter_sets": [{"id": "a"}]})


@pytest.mark.parametrize("value", [0, -2, True, 2.0, "4", None])
def test_shard_counts_refuses_what_is_not_a_whole_number_of_shards(value: Any) -> None:
    """A typo is refused by name in the discover job rather than read as one shard, none, or a crash later."""
    with pytest.raises(ValueError, match="pack_into_shards"):
        PackedParameterSets.shard_counts({"parameter_sets": [{"id": "b", "pack_into_shards": value}]})


def test_weighted_sorts_heaviest_first_and_keeps_ties_in_order() -> None:
    """The order every packer and every solo list starts from: weight down, then the given order."""
    setups = {"a": {"id": "a", "seconds": {"p": 5}}, "b": {"id": "b", "seconds": {"p": 9}}, "c": {"id": "c", "seconds": {"p": 5}}}
    pairs = [{"setup": sid, "param": "p"} for sid in ("a", "b", "c")]
    assert [(seconds, pair["setup"]) for seconds, _, pair in _weighted(pairs, setups)] == [(9, "b"), (5, "a"), (5, "c")]


def test_pack_puts_every_pair_in_one_shard_and_names_them_after_the_set() -> None:
    """Five pairs into two shards of two lanes: each pair once, no empty shard, the busiest lane as the shard's seconds.

    The 300 s pair and its second run fill both lanes of one shard; the four others share the other shard's lanes.
    """
    weighted = [(300.0, 0, {"setup": "big", "param": "y"})] + [(50.0, i, {"setup": f"s{i}", "param": "y"}) for i in range(1, 5)]
    cells = _pack("year-y", "year", weighted, 2, 2, lambda pair: 2 if pair["setup"] == "big" else 1)

    assert [cell["name"] for cell in cells] == ["year-y-1", "year-y-2"]
    assert sorted(pair for cell in cells for pair in _pairs_of(cell)) == sorted(("big" if i == 0 else f"s{i}", "y") for i in range(5))
    assert [(cell["count"], cell["seconds"], cell["jobs"], cell["horizon"]) for cell in cells] == [(1, 300, 2, "year"), (4, 100, 2, "year")]
    assert len(_pack("year-y", "year", weighted[:1], 4, 2, lambda pair: 1)) == 1


def _packed_config() -> dict:
    """The weighted config with a second, packed full-year set that the two year setups also run."""
    config = _weighted_config()
    config["parameter_sets"].append({"id": "full_year_900s", "factory": "full_year", "pack_into_shards": 1})
    config["setups"][0]["seconds"]["full_year_900s"] = 30
    return config


def test_runs_pack_a_packed_set_into_shards_running_every_mode_of_their_pairs() -> None:
    """golden-year's matrix: the packed set's pairs leave their run cells for one shard that runs their composed files too.

    Catches a packed pair keeping a run cell (run twice), a shard dropping the composed mode of a pair that has one, and
    the unpacked set losing its run cells.
    """
    cells = build_runs(_packed_config(), horizon="year", composed=frozenset({"heavy"}))["include"]
    shard = [cell for cell in cells if "mode" not in cell]

    assert [(cell["param"], cell["mode"]) for cell in cells if "mode" in cell] == [
        ("full_year_60s", "python"), ("full_year_60s", "composed"), ("full_year_60s", "python"),
    ]
    assert [(cell["name"], cell["modes"], cell["jobs"], cell["pairs"]) for cell in shard] == [
        ("year-full_year_900s-1", "python composed", PAIRS_AT_ONCE["year"], "big:full_year_900s heavy:full_year_900s"),
    ]
    without_composed = build_runs(_packed_config(), horizon="year")["include"]
    assert [cell["modes"] for cell in without_composed if "mode" not in cell] == ["python"]


def test_one_pair_per_job_packs_a_packed_set_and_gives_the_rest_a_job_each() -> None:
    """The bless's matrix: a packed set of the named horizon goes into its shards; its other sets keep a cell per pair.

    Where a horizon is cut into shards anyway (no ``one_pair_per_job``), the key changes nothing.
    """
    cells = build_shards(_packed_config(), 2, one_pair_per_job=frozenset({"year"}))["include"]
    year = [cell for cell in cells if cell["horizon"] == "year"]
    unpacked = _packed_config()
    del unpacked["parameter_sets"][2]["pack_into_shards"]

    assert [(cell["name"], cell["count"]) for cell in year] == [
        ("year-heavy-full_year_60s", 1), ("year-big-full_year_60s", 1), ("year-full_year_900s-1", 2),
    ]
    assert build_shards(_packed_config(), 2, horizon="year") == build_shards(unpacked, 2, horizon="year")


def test_runs_and_shards_exclude_each_other() -> None:
    """A cell is either one run or one shard; asking for both is refused rather than one silently winning."""
    with pytest.raises(SystemExit):
        main(["--horizon", "year", "--runs", "--shards", "4"])


def test_the_cli_prints_shards_as_one_json_line(capsys: pytest.CaptureFixture[str]) -> None:
    """The discover jobs write the output into ``$GITHUB_OUTPUT``, which takes one line."""
    assert main(["--horizon", "year", "--shards", "4"]) == 0
    printed = capsys.readouterr().out
    assert printed.count("\n") == 1
    assert json.loads(printed)["include"][0]["name"] == "year-1"


def test_the_cli_takes_several_horizons(capsys: pytest.CaptureFixture[str]) -> None:
    """golden-check asks for its three weeks in one call and gets four shards of each, and no full-year pair."""
    assert main(["--horizon", "week", "july_week", "october_week", "--shards", "4"]) == 0
    cells = json.loads(capsys.readouterr().out)["include"]

    assert [cell["name"] for cell in cells] == [
        f"{week}-{number}" for week in ("week", "july_week", "october_week") for number in (1, 2, 3, 4)
    ]
    assert sum(cell["count"] for cell in cells) == 47 + 23 + 46


def test_with_yaml_counts_each_pair_twice_on_two_lanes() -> None:
    """golden-check runs each pair's YAML twin beside it: the shard's lanes carry both runs.

    Catches the balance ignoring the twins, which would pack a shard as if it had half the work.
    With two shards of four lanes, the 250 s pair takes two lanes of one shard and the 240 s pair
    two of the other; the rest fill in without lengthening either.
    """
    config = _weighted_config()
    single = [c for c in build_shards(config, 2)["include"] if c["horizon"] == "week"]
    double = [c for c in build_shards(config, 2, with_yaml=True)["include"] if c["horizon"] == "week"]

    assert sorted(c["seconds"] for c in double) == [240, 250]
    assert sum(c["count"] for c in double) == sum(c["count"] for c in single) == 6
    assert {_pairs_of(c)[0][0] for c in double} == {"heavy", "big"}
    one_lane_year = build_shards(config, 1, horizon="year", with_yaml=True)["include"]
    # Two year pairs (470 s, and 120 s unmeasured) with their twins on the year's two lanes: 590 each.
    assert one_lane_year[0]["seconds"] == 470 + DEFAULT_PAIR_SECONDS


def test_with_composed_counts_a_third_run_for_a_setup_with_a_composed_file() -> None:
    """golden-check runs a pair's composed file beside its Python run and its twin: one more lane of its weight.

    Catches the balance ignoring the composed runs. With one shard of four lanes, the 250 s pair takes three lanes
    and the 240 s pair, two runs, cannot share a lane with it without ending at 490 s.
    """
    config = _weighted_config()
    one_shard = build_shards(config, 1, horizon="week", with_yaml=True, composed=frozenset({"heavy"}))["include"]
    assert one_shard[0]["seconds"] > build_shards(config, 1, horizon="week", with_yaml=True)["include"][0]["seconds"]
    year = build_shards(config, 1, horizon="year", composed=frozenset({"heavy"}))["include"]
    # The 470 s year pair and its composed file on the year's two lanes, the unmeasured pair after the shorter one.
    assert year[0]["seconds"] == 470 + DEFAULT_PAIR_SECONDS


def test_the_composed_setups_are_the_ones_with_a_composed_file_beside_the_config() -> None:
    """Every row of COMPOSED_TWINS is a canonical composed setup in ``golden_config.json`` with no duplicate composed run."""
    config = json.loads(REAL_CONFIG.read_text())
    canonical_composed = {
        setup["id"] for setup in config["setups"] if setup["path"].endswith(".composed.energy_system.yaml")
    }
    assert canonical_composed == set(COMPOSED_TWINS)
    assert "household_heatpump_building_sizer" in canonical_composed
    assert composed_setups(config, REPO_ROOT) == frozenset()
