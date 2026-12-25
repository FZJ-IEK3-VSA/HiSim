#!/usr/bin/env python3
"""Emit a GitHub Actions matrix from ``golden_config.json``.

Without ``--shards`` it prints ``{"include": [{"setup": <id>, "param": <id>}, ...]}`` — one
entry per (setup, parameter_set) pair the setup's own ``horizons`` restriction permits.
``--horizon week|july_week|october_week|year|day`` restricts to the parameter sets built by the matching
``SimulationParameters`` factory, so each CI tier fans out only its own pairs. It takes several horizons:
``--horizon week july_week october_week`` emits the cells of the three, one horizon after the other.

The golden workflows use ``--shards N``: each matrix cell is then a *shard*, a list of pairs one
job runs several at a time (``golden_check.py --pairs ... --jobs <jobs>``), because a job per pair
paid about a minute of container, checkout and install for 6 to 250 s of simulation. Each horizon
is cut into at most N shards of its own, so a shard never mixes a week pair with a year pair and
its ``jobs`` — how many pairs run at once — can follow the horizon's memory (see
:data:`PAIRS_AT_ONCE`). A cell reads::

    {"name": "week-1", "horizon": "week", "jobs": 4, "count": 6, "seconds": 254,
     "pairs": "setup_a:one_week_60s setup_b:one_week_60s ..."}

``pairs`` is space-separated ``setup:param`` tokens, heaviest first, so the pairs the runner
starts first are the ones that would otherwise finish last; ``seconds`` is the shard's expected
wall time, its runs spread over ``jobs`` lanes.

``--with-yaml`` is for golden-check, whose shards run each pair's Python setup and its recorded
YAML twin side by side in one pool (``golden_check.py --mode both``): every pair then counts as
two runs of its weight, on two different lanes. The twin weighs what its Python pair weighs; the
two measured within about 10 % of each other when they were still separate jobs.

``--runs`` is for golden-year, which gives every run a job of its own instead (``golden_check.py --mode
<mode> --jobs 1 --pairs <pair>``): one cell per (pair, mode), so the tier's wall time is its slowest
single run rather than its busiest shard, and a cell reads::

    {"name": "python-setup_a-full_year_60s", "setup": "setup_a", "param": "full_year_60s",
     "mode": "python", "pair": "setup_a:full_year_60s", "seconds": 623,
     "modes": "python", "jobs": 1, "pairs": "setup_a:full_year_60s"}

The cells come heaviest first, so the runs that would otherwise finish last are queued first when
the runners are busy. ``--runs`` takes ``--with-yaml`` and ``--with-composed`` like ``--shards``.

**Packed parameter sets.** A parameter set whose runs are too short to be worth a job each carries
``"pack_into_shards": N`` in the config (:class:`PackedParameterSets`). In ``--runs`` and in a horizon
named by ``--one-pair-per-job``, its pairs then go into N shards of their own, packed by the same rule
as every other shard (:func:`_pack`), and with ``--runs`` such a shard runs all its pairs' modes from
one pool (``golden_check.py --mode python composed --jobs 2 --pairs ...``)::

    {"name": "year-full_year_900s-1", "horizon": "year", "jobs": 2, "count": 6, "seconds": 166,
     "pairs": "setup_a:full_year_900s ...", "modes": "python composed"}

Every ``--runs`` cell carries ``modes``, ``jobs`` and ``pairs``, so one workflow job serves both kinds.

``--one-pair-per-job HORIZON`` is for the bless (golden-update.yml), which mixes the two: with
``--shards`` it gives every pair of the named horizon a shard of its own, while the other horizons
are still cut into shards. The bless gives the long full-year pairs a job each and keeps the short
week pairs in a few shards. Such a cell has the shard form, so one workflow job serves both kinds,
and reads::

    {"name": "year-setup_a-full_year_60s", "horizon": "year", "jobs": 1, "count": 1, "seconds": 623,
     "pairs": "setup_a:full_year_60s"}

``jobs`` is the number of runs of the pair (one, or more with ``--with-yaml`` and
``--with-composed``), all at once. These cells come first, heaviest first, ahead of the shards.

``--with-composed`` adds the ``composed`` mode's run (``golden_check.py --mode all``, or ``--mode
python composed`` in the year tier) for every pair whose setup has a composed file,
``energy_systems/<stem>.composed.energy_system.yaml`` beside the config's repository
(:func:`composed_setups`; ``tests/assemblies/test_composed_twins.py`` holds those files equal to the
table ``golden_check.py`` reads them through). That run weighs what its Python pair weighs too, on
a lane of its own.

**The weight is the pair's measured duration, kept in the config.** A setup entry may carry
``"seconds": {"<parameter set id>": <s>}``: the wall time of the pair's ``golden_check.py`` step
on a GitHub runner, as last measured (``report.json`` records ``duration_s`` per pair, which is
where a refreshed number comes from). A pair without one weighs :data:`DEFAULT_PAIR_SECONDS`.
The numbers only steer the balance — a stale one makes a shard finish a little later, never makes
the gate cover less — so they are refreshed when a shard's wall time drifts, not on every change.
The balance is over lanes, not over sums alone: a shard runs ``jobs`` runs at once, so its wall
time is its busiest lane. The pairs go longest first, each onto a shard's lightest lane (with
``--with-yaml``, its two lightest lanes). Among the
shards where it does not lengthen the longest lane of the whole horizon (which the heaviest pair
sets and no split can undercut), it goes to the one with the least work in total, so the shards
carry about equal CPU; when it would lengthen it everywhere, it goes where the result is shortest.

Deliberately depends on the standard library only (no ``hisim`` / ``runner``
import): it runs in the lightweight ``discover`` job before dependencies are
installed. The horizon vocabulary and the participation rule live in
``golden_horizons.py``, the one home the runner reads them from too, so the
matrix CI fans out and the pairs the runner executes can never silently
disagree.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable, ClassVar, Optional

try:  # importable both as ``scripts.golden_matrix`` (tests) and as a script from ``scripts/``
    from golden_horizons import HorizonVocabulary  # type: ignore[import-not-found]
except ModuleNotFoundError:  # pragma: no cover - depends on how scripts/ is on the path
    from scripts.golden_horizons import HorizonVocabulary

DEFAULT_CONFIG_PATH = Path(__file__).parent / "golden_config.json"

# The vocabulary under its established local names; the definitions live in golden_horizons.
HORIZON_FACTORIES = HorizonVocabulary.HORIZON_FACTORIES
FACTORY_HORIZONS = HorizonVocabulary.FACTORY_HORIZONS

#: How many pairs of a horizon one job runs at once, set by memory on a 16 GB runner: a week pair
#: (January's, July's or October's) peaks at about 1.2 GiB, so four fit beside the runner's four cores; a
#: full-year pair holds its year of results and peaks at about 6 GiB, so two.
PAIRS_AT_ONCE: dict[str, int] = {"day": 4, "week": 4, "july_week": 4, "october_week": 4, "year": 2}

#: The weight of a pair whose setup records no ``seconds`` for it: a typical building-sizer week.
DEFAULT_PAIR_SECONDS = 120


def setup_runs_factory(setup: dict, factory: str) -> bool:
    """Whether a config setup entry participates in parameter sets built by ``factory``.

    A setup without a ``horizons`` key runs everything; every setup of the shipped config is
    one (owner decision 2026-10-11: every system setup has a full-year golden). A setup with
    one runs only the horizons it names. The rule itself lives in :class:`HorizonVocabulary`,
    shared with the runner.
    """
    return bool(HorizonVocabulary.runs_factory(setup.get("horizons"), factory))


def build_matrix(config: dict, horizon: Optional[str] = None) -> dict:
    """Return a GitHub matrix dict for the config's permitted pairs, optionally filtered.

    The config is validated before anything is emitted: a malformed ``horizons`` value or an
    unmapped factory fails the discover job loudly instead of silently shrinking the matrix —
    a gate that quietly covers less is the one failure a matrix emitter must never allow.

    Raises:
        ValueError: if ``horizon`` is not one of :data:`HORIZON_FACTORIES`, a setup's
            ``horizons`` is malformed, or a parameter set's factory maps to no horizon.
    """
    for setup in config["setups"]:
        HorizonVocabulary.check_horizons(setup.get("horizons"), f"setup {setup.get('id')!r}")
    for param in config["parameter_sets"]:
        HorizonVocabulary.check_factory(param["factory"], f"parameter set {param.get('id')!r}")

    param_sets = config["parameter_sets"]
    if horizon is not None:
        if horizon not in HORIZON_FACTORIES:
            raise ValueError(f"Unknown horizon {horizon!r}; choose from {sorted(HORIZON_FACTORIES)}.")
        factory = HORIZON_FACTORIES[horizon]
        param_sets = [p for p in param_sets if p["factory"] == factory]

    include = [
        {"setup": setup["id"], "param": param["id"]}
        for setup in config["setups"]
        for param in param_sets
        if setup_runs_factory(setup, param["factory"])
    ]
    return {"include": include}


def pair_seconds(setup: dict, param_id: str) -> float:
    """Return the weight of one pair: the setup's recorded seconds for it, or the default.

    Raises:
        ValueError: if the setup's ``seconds`` is not a mapping of parameter-set ids to positive
            numbers. A typo'd weight is refused rather than silently read as the default.
    """
    recorded: Any = setup.get("seconds", {})
    if not isinstance(recorded, dict) or not all(
        isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
        for value in recorded.values()
    ):
        raise ValueError(
            f"setup {setup.get('id')!r}: 'seconds' must map parameter-set ids to positive numbers, "
            f"not {recorded!r}."
        )
    return float(recorded.get(param_id, DEFAULT_PAIR_SECONDS))


def _choose_shard(lanes: list[list[float]], seconds: float, runs: int) -> int:
    """Return the index of the shard the next (no longer than any before) pair goes to.

    ``lanes`` holds each shard's lane loads so far; the pair adds ``seconds`` to its ``runs``
    lightest lanes. The rule that picks the shard is the module docstring's.
    """
    longest = max(load for shard in lanes for load in shard)
    ends = [max(*shard, sorted(shard)[runs - 1] + seconds) for shard in lanes]
    totals = [sum(shard) for shard in lanes]
    fitting = [index for index, end in enumerate(ends) if end <= longest]
    if fitting:
        return min(fitting, key=lambda index: (totals[index], index))
    return min(range(len(lanes)), key=lambda index: (ends[index], totals[index], index))


class PackedParameterSets:
    """The parameter sets whose pairs are packed into shards where a tier would give each pair a job of its own.

    A parameter set opts in with ``"pack_into_shards": N`` in ``golden_config.json``: in ``--runs``
    (golden-year) and in a horizon named by ``--one-pair-per-job`` (the bless's full-year pairs), its
    pairs then go into at most N shards of their own, packed by the same longest-first rule as the
    week shards (:func:`_pack`), instead of one job each. Example: ``full_year_900s`` carries
    ``"pack_into_shards": 4``, so golden-year runs its 23 pairs and their composed runs in four jobs,
    while ``full_year_60s``, which carries no key, keeps one job per run. Everywhere else the key changes
    nothing: a horizon that is cut into shards anyway (golden-check's week) is cut as a whole.

    Why an explicit key and not a threshold on the measured ``seconds``: a pair would then change its job
    layout whenever its weight is refreshed across the threshold, with nothing in the config saying so.
    """

    #: The parameter-set key that names the shard count.
    KEY: ClassVar[str] = "pack_into_shards"

    @classmethod
    def shard_counts(cls, config: dict) -> dict[str, int]:
        """Return the shard count of every parameter set that carries the key, by set id, in config order.

        Example: ``{"full_year_900s": 4}`` for the shipped config.

        Args:
            config: the parsed ``golden_config.json``.

        Returns:
            The shard counts; empty when no set carries the key.

        Raises:
            ValueError: if a value is not a whole number of at least one (a ``bool`` included), so a typo
                is refused in the discover job rather than read as one shard or none.
        """
        counts: dict[str, int] = {}
        for param in config["parameter_sets"]:
            if cls.KEY not in param:
                continue
            value = param[cls.KEY]
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(
                    f"parameter set {param.get('id')!r}: {cls.KEY!r} must be a whole number of shards, at least 1, not {value!r}."
                )
            counts[param["id"]] = value
        return counts


def _pack(
    name: str,
    horizon: str,
    weighted: list[tuple[float, int, dict]],
    count: int,
    jobs: int,
    runs_of: Callable[[dict], int],
) -> list[dict]:
    """Pack weighted pairs into at most ``count`` shards of ``jobs`` lanes each; the one packer of every shard.

    ``weighted`` holds ``(seconds, position, pair)`` sorted heaviest first; each pair puts ``runs_of(pair)``
    runs of its weight (at most ``jobs``) onto its shard's lightest lanes, the shard chosen by
    :func:`_choose_shard`. The shards are named ``<name>-1``, ``<name>-2``, ...; a shard's ``seconds`` is its
    busiest lane. Example: ``_pack("week", "week", weighted, 4, 4, runs_of)`` gives golden-check's four week
    shards. Fewer shards than ``count`` come out when there are fewer pairs, so none is empty.
    """
    count = min(count, len(weighted))
    lanes = [[0.0] * jobs for _ in range(count)]
    chosen: list[list[dict]] = [[] for _ in range(count)]
    for seconds, _, pair in weighted:
        runs = min(runs_of(pair), jobs)
        target = _choose_shard(lanes, seconds, runs)
        lane = lanes[target]
        for _ in range(runs):
            lane[lane.index(min(lane))] += seconds
        chosen[target].append(pair)
    return [
        {
            "name": f"{name}-{index + 1}",
            "horizon": horizon,
            "jobs": jobs,
            "count": len(chosen[index]),
            "seconds": round(max(lanes[index])),
            "pairs": " ".join(f"{pair['setup']}:{pair['param']}" for pair in chosen[index]),
        }
        for index in range(count)
    ]


def _weighted(pairs: list[dict], setups: dict[str, dict]) -> list[tuple[float, int, dict]]:
    """Return ``(seconds, position, pair)`` for every pair, heaviest first, ties in the given order."""
    return sorted(
        ((pair_seconds(setups[p["setup"]], p["param"]), position, p) for position, p in enumerate(pairs)),
        key=lambda item: (-item[0], item[1]),
    )


#: File suffixes of declarative energy-system files (no separate Python twin).
ENERGY_SYSTEM_SUFFIXES = (".energy_system.yaml", ".energy_system.yml")


def _is_energy_system_path(path: str) -> bool:
    """Whether a config setup path already names a declarative energy-system file."""
    return path.endswith(ENERGY_SYSTEM_SUFFIXES)


def composed_setups(config: dict, repo_root: Path) -> frozenset[str]:
    """The ids of the config's Python setups that also have a composed twin in ``repo_root/energy_systems/``.

    Setups whose canonical ``path`` already names a declarative energy-system file are excluded because
    they run directly as the primary setup rather than as a second ``composed`` mode run.
    """
    return frozenset(
        setup["id"]
        for setup in config["setups"]
        if not _is_energy_system_path(setup["path"])
        and (repo_root / "energy_systems" / f"{Path(setup['path']).stem}.composed.energy_system.yaml").exists()
    )


def build_shards(
    config: dict,
    shards: int,
    horizon: Optional[str] = None,
    with_yaml: bool = False,
    composed: frozenset[str] = frozenset(),
    one_pair_per_job: frozenset[str] = frozenset(),
) -> dict:
    """Return a GitHub matrix whose cells are shards: balanced lists of pairs, per horizon.

    Every pair :func:`build_matrix` would emit lands in exactly one shard. Each horizon gets at
    most ``shards`` shards (fewer when it has fewer pairs; never an empty one), balanced by
    :func:`pair_seconds` over the shards' :data:`PAIRS_AT_ONCE` lanes with the longest-first
    greedy rule (see the module docstring). ``with_yaml`` counts each pair twice, its Python
    run and its YAML twin side by side, and a pair whose setup is in ``composed`` (the ids of
    :func:`composed_setups`) counts once more, for its composed file. Ties keep config order, so
    the output is deterministic.

    A horizon named in ``one_pair_per_job`` is not cut into shards: every pair of it gets a cell
    of its own, its ``jobs`` the pair's number of runs, and those cells come first, heaviest first
    (for example the bless's full-year pairs, ``{"year"}``). The exception are the pairs of a parameter
    set with ``pack_into_shards`` (:class:`PackedParameterSets`): they go into that many shards of their
    own, named ``<horizon>-<set id>-<n>``, after the solo cells.

    Raises:
        ValueError: if ``shards`` is less than one, ``one_pair_per_job`` names an unknown horizon,
            a ``seconds`` weight is malformed or names a parameter set the config does not have,
            or :func:`build_matrix` refuses the config.
    """
    if shards < 1:
        raise ValueError(f"--shards must be at least 1, not {shards}.")
    unknown_horizons = sorted(set(one_pair_per_job) - set(HORIZON_FACTORIES))
    if unknown_horizons:
        raise ValueError(f"Unknown horizons {unknown_horizons}; choose from {sorted(HORIZON_FACTORIES)}.")
    pairs = build_matrix(config, horizon=horizon)["include"]
    setups = {setup["id"]: setup for setup in config["setups"]}
    params = {param["id"]: param for param in config["parameter_sets"]}
    for setup in config["setups"]:
        pair_seconds(setup, "")  # refuses a malformed 'seconds' before its keys are read
        unknown = sorted(set(setup.get("seconds", {})) - set(params))
        if unknown:
            raise ValueError(f"setup {setup['id']!r}: 'seconds' names unknown parameter sets {unknown}.")
    packed = PackedParameterSets.shard_counts(config)

    def runs_of(pair: dict) -> int:
        is_yaml_primary = _is_energy_system_path(setups[pair["setup"]]["path"])
        return 1 + (with_yaml and not is_yaml_primary) + (pair["setup"] in composed)

    solos: list[dict] = []
    include = []
    for name in HORIZON_FACTORIES:  # the horizons in their listed order: a stable cell order
        members = [p for p in pairs if FACTORY_HORIZONS[params[p["param"]]["factory"]] == name]
        if not members:
            continue
        weighted = _weighted(members, setups)
        if name in one_pair_per_job:
            for param_id, count in packed.items():
                own = [item for item in weighted if item[2]["param"] == param_id]
                if own:
                    include.extend(_pack(f"{name}-{param_id}", name, own, count, PAIRS_AT_ONCE[name], runs_of))
            for seconds, _, pair in weighted:
                if pair["param"] in packed:
                    continue
                solos.append(
                    {
                        "name": f"{name}-{pair['setup']}-{pair['param']}",
                        "horizon": name,
                        "jobs": runs_of(pair),
                        "count": 1,
                        "seconds": round(seconds),
                        "pairs": f"{pair['setup']}:{pair['param']}",
                    }
                )
            continue
        include.extend(_pack(name, name, weighted, shards, PAIRS_AT_ONCE[name], runs_of))
    # sorted() is stable: equal weights keep the horizon order and, within one, config order.
    return {"include": sorted(solos, key=lambda cell: -cell["seconds"]) + include}


def build_runs(
    config: dict,
    horizon: Optional[str] = None,
    with_yaml: bool = False,
    composed: frozenset[str] = frozenset(),
) -> dict:
    """Return a GitHub matrix with one cell per run: every pair's Python run, and its other modes.

    Every pair :func:`build_matrix` would emit gets a ``python`` cell; ``with_yaml`` adds a ``yaml``
    cell for each, and a pair whose setup is in ``composed`` (the ids of :func:`composed_setups`) a
    ``composed`` cell. Each cell weighs its pair's :func:`pair_seconds`, the other modes weighing
    what the Python run weighs, as in :func:`build_shards`. The cells are sorted heaviest first,
    ties in config order and then python, yaml, composed, so the output is deterministic.

    The pairs of a parameter set with ``pack_into_shards`` (:class:`PackedParameterSets`) get no cells
    of their own: they are packed into that many shards by :func:`_pack`, each shard running all its
    pairs' modes from one pool of its horizon's :data:`PAIRS_AT_ONCE` children. Every cell therefore
    carries what the job runs, ``modes``, ``jobs`` and ``pairs``: a run cell ``"python"``, ``1`` and its
    one pair; a shard cell ``"python composed"`` (the modes of its pairs), ``2`` and its pairs.

    Raises:
        ValueError: if a ``seconds`` weight is malformed or names a parameter set the config does
            not have, or :func:`build_matrix` refuses the config.
    """
    pairs = build_matrix(config, horizon=horizon)["include"]
    setups = {setup["id"]: setup for setup in config["setups"]}
    params = {param["id"]: param for param in config["parameter_sets"]}
    for setup in config["setups"]:
        pair_seconds(setup, "")  # refuses a malformed 'seconds' before its keys are read
        unknown = sorted(set(setup.get("seconds", {})) - set(params))
        if unknown:
            raise ValueError(f"setup {setup['id']!r}: 'seconds' names unknown parameter sets {unknown}.")
    packed = PackedParameterSets.shard_counts(config)

    def modes_of(pair: dict) -> list[str]:
        is_yaml_primary = _is_energy_system_path(setups[pair["setup"]]["path"])
        return ["python"] + ["yaml"] * (with_yaml and not is_yaml_primary) + ["composed"] * (pair["setup"] in composed)

    cells = []
    for pair in pairs:
        if pair["param"] in packed:
            continue
        seconds = pair_seconds(setups[pair["setup"]], pair["param"])
        for mode in modes_of(pair):
            token = f"{pair['setup']}:{pair['param']}"
            cells.append(
                {
                    "name": f"{mode}-{pair['setup']}-{pair['param']}",
                    "setup": pair["setup"],
                    "param": pair["param"],
                    "mode": mode,
                    "pair": token,
                    "seconds": round(seconds),
                    "modes": mode,
                    "jobs": 1,
                    "pairs": token,
                }
            )
    for param_id, count in packed.items():
        own = [pair for pair in pairs if pair["param"] == param_id]
        if not own:
            continue
        horizon_name = FACTORY_HORIZONS[params[param_id]["factory"]]
        shards = _pack(
            f"{horizon_name}-{param_id}", horizon_name, _weighted(own, setups), count, PAIRS_AT_ONCE[horizon_name],
            lambda pair: len(modes_of(pair)),
        )
        by_token = {f"{pair['setup']}:{pair['param']}": pair for pair in own}
        for shard in shards:
            members = [by_token[token] for token in shard["pairs"].split()]
            shard_modes = [mode for mode in ("python", "yaml", "composed") if any(mode in modes_of(pair) for pair in members)]
            cells.append({**shard, "modes": " ".join(shard_modes)})
    # sorted() is stable: equal weights keep config order, and within a pair python, yaml, composed.
    return {"include": sorted(cells, key=lambda cell: -cell["seconds"])}


def _parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    """Parses the command line of one matrix emission."""
    parser = argparse.ArgumentParser(description="Emit a GitHub Actions matrix from golden_config.json.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--horizon", choices=sorted(HORIZON_FACTORIES), nargs="+", default=None, help="One or more horizons; without it, all.")
    parser.add_argument(
        "--shards",
        type=int,
        default=None,
        help="Emit at most this many shards per horizon, each a list of pairs, instead of one cell per pair.",
    )
    parser.add_argument(
        "--runs",
        action="store_true",
        help="Emit one cell per run, every pair's Python run and its other modes each a job of its own, "
        "instead of one cell per pair or shard.",
    )
    parser.add_argument(
        "--one-pair-per-job",
        action="append",
        choices=sorted(HORIZON_FACTORIES),
        default=[],
        metavar="HORIZON",
        help="With --shards: give every pair of this horizon a cell of its own instead of a place in a shard "
        "(repeatable).",
    )
    parser.add_argument(
        "--with-yaml",
        action="store_true",
        help="Balance the shards for running each pair's YAML twin beside it (golden_check.py --mode both).",
    )
    parser.add_argument(
        "--with-composed",
        action="store_true",
        help="Balance the shards for running each pair's composed file beside it, where the setup has one "
        "(golden_check.py --mode all, or --mode python composed).",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    """Prints the matrix as one compact JSON line, ready for ``$GITHUB_OUTPUT``."""
    args = _parse_args(argv)
    if args.runs and args.shards is not None:
        raise SystemExit("--runs and --shards exclude each other: a cell is either one run or one shard.")
    if args.one_pair_per_job and args.shards is None:
        raise SystemExit("--one-pair-per-job needs --shards: it names the horizons the shards leave out.")
    config = json.loads(args.config.read_text())
    composed = composed_setups(config, args.config.resolve().parent.parent) if args.with_composed else frozenset()
    include = []
    for horizon in args.horizon or [None]:
        if args.runs:
            matrix = build_runs(config, horizon=horizon, with_yaml=args.with_yaml, composed=composed)
        elif args.shards is None:
            matrix = build_matrix(config, horizon=horizon)
        else:
            matrix = build_shards(
                config,
                args.shards,
                horizon=horizon,
                with_yaml=args.with_yaml,
                composed=composed,
                one_pair_per_job=frozenset(args.one_pair_per_job),
            )
        include.extend(matrix["include"])
    # Compact single line: consumed by ``echo "matrix=$(...)" >> $GITHUB_OUTPUT``.
    print(json.dumps({"include": include}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
