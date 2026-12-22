#!/usr/bin/env python3
"""Regenerate ("bless") golden KPI references for HiSim.

Runs the configured ``(setup, parameter_set)`` pairs through HiSim, turns each
run's ``all_kpis.json`` into golden leaves (:func:`scripts.golden_kpis.golden_leaves`:
one leaf per KPI, keyed by its dotted address, carrying value, unit and the address
fields), and writes one committed golden file per pair to
``golden_references/<setup_id>__<param_id>.json`` plus an informational
``manifest.json``.

Every golden file always carries the full KPI mapping; what the bless limits is
the *diff*. The bless is *sticky*: where a golden already exists, every key whose
fresh leaf the gate itself would accept (:func:`scripts.golden_kpis.compare` at
the very tolerances ``golden_check.py`` applies: the value within tolerance, the
unit and the address fields equal) keeps its stored leaf, so only keys that
genuinely moved or appeared reach the diff — a changed unit always does — and a
file whose leaves come out identical is not rewritten at all. Nothing ever disappears: a key the fresh run
no longer produces stays in the file (the gate then keeps failing with "missing
KPI" until someone retires it deliberately) and is named in the pair's summary.

Pass ``--force-rewrite`` to dump the fresh mapping verbatim instead, ignoring
whatever is on disk — the way to clear accumulated noise, to drop a retired KPI,
and to repair a golden that has become unreadable or is in a form this script no
longer reads (the old flat ``dotted key -> value`` form is refused, never merged onto).

Blessing is deliberate and, per spec, driven by the ``golden-update.yml`` CI job
so the reference environment matches the check environment. It may be run locally
for inspection, but locally produced goldens are not the canonical committed ones.
"""
from __future__ import annotations

import argparse
import functools
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

# Make the repo root importable whether invoked as ``python scripts/golden_update.py``
# or imported as ``scripts.golden_update`` (so ``hisim`` and siblings both resolve).
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:  # run as a script from scripts/ ...
    from golden_kpis import (  # type: ignore[import-not-found]
        ABS_TOL,
        REL_TOL,
        UNIT,
        GoldenFormatError,
        compare,
        load_golden,
    )
    from runner import (  # type: ignore[import-not-found]
        GoldenConfig,
        RunResult,
        add_lpg_source_argument,
        environment_metadata,
        filter_config,
        load_config,
        parse_pair,
        run_all,
        with_lpg_source,
    )
except ModuleNotFoundError:  # ... or imported as scripts.golden_update (tests)
    from scripts.golden_kpis import ABS_TOL, REL_TOL, UNIT, GoldenFormatError, compare, load_golden
    from scripts.runner import (
        GoldenConfig,
        RunResult,
        add_lpg_source_argument,
        environment_metadata,
        filter_config,
        load_config,
        parse_pair,
        run_all,
        with_lpg_source,
    )

DEFAULT_REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = Path(__file__).parent / "golden_config.json"
DEFAULT_GOLDEN_DIR = DEFAULT_REPO_ROOT / "golden_references"
DEFAULT_RESULTS_ROOT = DEFAULT_REPO_ROOT / "results"

RunFn = Callable[[GoldenConfig, Path, Path, str], list[RunResult]]

#: How many moved/new keys a summary line still names one by one. Beyond that the
#: line only counts them; the diff itself is the place to read a long list. Absent
#: keys are named regardless — they are the ones nobody would otherwise notice.
MAX_NAMED_KEYS = 10


class UnusableGoldenError(RuntimeError):
    """The golden file for a pair exists but cannot be merged onto.

    Raised for a file that will not parse, or that is not an object of golden leaves
    whose keys agree with their fields (:func:`scripts.golden_kpis.read_golden`) —
    the old flat ``dotted key -> value`` form included. Merging onto such a file
    would quietly produce nonsense, so the pair fails like a failed run;
    ``--force-rewrite`` bypasses the load and is the sanctioned repair path.
    """


def golden_filename(setup_id: str, parameter_set_id: str) -> str:
    """Return the committed golden filename for a pair."""
    return f"{setup_id}__{parameter_set_id}.json"


@dataclass(frozen=True)
class MergeRecord:
    """What merging a fresh KPI mapping onto a stored golden did, key by key.

    ``unit_changed`` names the moved keys whose unit changed (each is in ``moved`` too).
    """

    merged: dict[str, Any]
    moved: tuple[str, ...]
    new: tuple[str, ...]
    absent: tuple[str, ...]
    kept: int
    unit_changed: tuple[str, ...] = ()

    @property
    def changed(self) -> bool:
        """True when some value in the file itself moved or newly appeared."""
        return bool(self.moved or self.new)


@dataclass(frozen=True)
class BlessOutcome:
    """What blessing one pair did to its golden file.

    ``record`` is ``None`` when there was nothing to merge onto — a first bless, or
    a ``--force-rewrite`` that ignored the stored values — and the fresh mapping was
    written verbatim.
    """

    path: Path
    rewritten: bool
    record: Optional[MergeRecord]


def _load_existing_golden(path: Path) -> Optional[dict[str, Any]]:
    """Return the golden mapping currently on disk, or ``None`` if the file is absent.

    An absent file simply means "no old values to keep" — the fresh run is then
    written verbatim, as it always was.

    Raises:
        UnusableGoldenError: the file exists but cannot be merged onto (unreadable,
            or not the golden leaf form; the message says how to re-bless).
    """
    if not path.is_file():
        return None
    try:
        stored: dict[str, Any] = load_golden(path)
    except GoldenFormatError as exc:
        raise UnusableGoldenError(str(exc)) from exc
    return stored


def _deviation_kinds(key: str, old_leaf: Any, new_leaf: Any) -> set[str]:
    """The kinds of deviation the gate would report for ``new_leaf`` where the golden holds ``old_leaf``.

    The keep threshold is the gate's own: ``REL_TOL``/``ABS_TOL`` of
    :mod:`scripts.golden_kpis`, the tolerances the CI gates run at, and the unit and
    address fields compared exactly — asked of :func:`scripts.golden_kpis.compare`
    itself, one key at a time, so a leaf kept by a bless and a leaf passed by the
    gate can never drift apart. An empty set means the gate accepts the fresh leaf.
    """
    return {
        deviation.kind
        for deviation in compare("bless", {key: new_leaf}, {key: old_leaf}, rel_tol=REL_TOL, abs_tol=ABS_TOL)
    }


def merge_into_golden(old: dict[str, Any], new: dict[str, Any]) -> MergeRecord:
    """Merge a fresh KPI mapping onto an existing golden, and record what happened.

    Every key the gate would have accepted unchanged keeps its stored leaf; keys
    whose value deviates beyond tolerance, whose unit or address fields changed, or
    that are new take the fresh leaf; keys the fresh
    run no longer produces are **kept** with their stored value, so nothing is ever
    silently removed from a golden — the gate goes on reporting them as missing
    until someone retires them deliberately with ``--force-rewrite``.

    Args:
        old: the golden mapping currently committed for this pair.
        new: the freshly computed mapping.

    Returns:
        MergeRecord: the mapping to store plus the moved/new/absent keys and the
        number of keys kept within tolerance.
    """
    merged: dict[str, Any] = {}
    moved: list[str] = []
    unit_changed: list[str] = []
    fresh: list[str] = []
    kept = 0
    for key, new_leaf in new.items():
        if key not in old:
            merged[key] = new_leaf
            fresh.append(key)
            continue
        kinds = _deviation_kinds(key, old[key], new_leaf)
        if not kinds:
            merged[key] = old[key]
            kept += 1
            continue
        merged[key] = new_leaf
        moved.append(key)
        if UNIT in kinds:
            unit_changed.append(key)
    absent = [key for key in old if key not in new]
    for key in absent:
        merged[key] = old[key]
    return MergeRecord(
        merged=merged,
        moved=tuple(moved),
        new=tuple(fresh),
        absent=tuple(absent),
        kept=kept,
        unit_changed=tuple(unit_changed),
    )


def summarize_record(record: MergeRecord) -> str:
    """Render one merge as the single human line a bless prints per pair.

    ``"unchanged"`` when no value moved, appeared or went absent; otherwise the
    counts — ``"N moved, M new, K absent (kept), J within tolerance kept"`` — naming
    the moved and new keys while there are at most :data:`MAX_NAMED_KEYS` of them,
    and always naming the absent ones and the moved keys whose unit changed.
    """
    if not record.changed and not record.absent:
        return "unchanged"
    summary = (
        f"{len(record.moved)} moved, {len(record.new)} new, {len(record.absent)} absent (kept), "
        f"{record.kept} within tolerance kept"
    )
    parts: list[str] = []
    if len(record.moved) + len(record.new) <= MAX_NAMED_KEYS:
        if record.moved:
            parts.append("moved: " + ", ".join(record.moved))
        if record.new:
            parts.append("new: " + ", ".join(record.new))
    if record.absent:
        parts.append("absent: " + ", ".join(record.absent))
    if record.unit_changed:
        parts.append("unit changed: " + ", ".join(record.unit_changed))
    if not parts:
        return summary
    return summary + " — " + "; ".join(parts)


def write_golden(golden_dir: Path, result: RunResult, force_rewrite: bool = False) -> BlessOutcome:
    """Write one pair's golden leaves to its golden file (sorted, indented).

    Leaves the gate would have accepted are carried over from the golden already on
    disk (see :func:`merge_into_golden`), and a file whose leaves do not change is
    left untouched — value-level, so a hand-formatted golden that says the same
    thing keeps its formatting and its mtime and a bless that found nothing leaves
    no diff behind. With ``force_rewrite`` the file on disk is never read, so a golden
    in a form this script refuses (the old flat form) is replaced without a look.

    Args:
        golden_dir: directory holding the committed goldens.
        result: one pair's successful run.
        force_rewrite: dump the fresh leaves verbatim, ignoring (and never reading) the stored file.

    Returns:
        BlessOutcome: the file's path, whether it was rewritten, and the merge record.

    Raises:
        UnusableGoldenError: the stored golden exists but cannot be merged onto.
    """
    golden_dir.mkdir(parents=True, exist_ok=True)
    path = golden_dir / golden_filename(result.setup_id, result.parameter_set_id)
    old = None if force_rewrite else _load_existing_golden(path)
    if old is None:
        path.write_text(json.dumps(result.kpis, indent=2, sort_keys=True))
        return BlessOutcome(path, True, None)

    record = merge_into_golden(old, result.kpis)
    if old == record.merged:
        return BlessOutcome(path, False, record)
    path.write_text(json.dumps(record.merged, indent=2, sort_keys=True))
    return BlessOutcome(path, True, record)


def write_manifest(golden_dir: Path, config_path: Path) -> Path:
    """Write an informational ``manifest.json`` by scanning ``golden_dir``.

    Records environment metadata plus the sorted list of golden files currently
    present. Scan-based so it works whether the directory was filled by one full
    local run or assembled from many per-pair CI legs.
    """
    golden_dir.mkdir(parents=True, exist_ok=True)
    golden_files = sorted(p.name for p in golden_dir.glob("*.json") if p.name != "manifest.json")
    manifest = {**environment_metadata(config_path), "golden_files": golden_files}
    path = golden_dir / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    return path


def main(
    config_path: Path = DEFAULT_CONFIG_PATH,
    golden_dir: Path = DEFAULT_GOLDEN_DIR,
    results_root: Path = DEFAULT_RESULTS_ROOT,
    repo_root: Path = DEFAULT_REPO_ROOT,
    setup_id: Optional[str] = None,
    param_id: Optional[str] = None,
    manifest_only: bool = False,
    force_rewrite: bool = False,
    run_fn: RunFn = run_all,
    pairs: Optional[list[tuple[str, str]]] = None,
    lpg_source: Optional[str] = None,
) -> int:
    """Run the (filtered) pairs, write golden files + manifest. Return exit code.

    ``manifest_only`` skips running and just (re)writes the manifest from the
    files already in ``golden_dir`` — used by the CI ``collect`` job after it has
    assembled per-pair goldens from artifacts. ``force_rewrite`` disables the
    sticky merge and dumps every fresh mapping verbatim. Returns non-zero if any
    pair errored — a failed run, or a stored golden that cannot be merged onto —
    so a bless run fails visibly. ``pairs`` restricts the bless to exactly those pairs, in
    that order (a CI shard). ``lpg_source`` is who computes a household the inputs cache lacks
    (:func:`with_lpg_source`).
    """
    config = load_config(config_path)  # fail hard on a missing/invalid config

    if manifest_only:
        manifest_path = write_manifest(golden_dir, config_path)
        print(f"Golden update (manifest only): wrote {manifest_path}")
        return 0

    config = with_lpg_source(filter_config(config, setup_id=setup_id, param_id=param_id, pairs=pairs), lpg_source)
    results = run_fn(config, results_root, repo_root, "golden-update")

    rewritten = 0
    unchanged = 0
    failures: list[str] = []
    for result in results:
        name = f"{result.setup_id}/{result.parameter_set_id}"
        if result.error is not None:
            failures.append(f"  ERROR {name}:\n{result.error}")
            continue
        try:
            outcome = write_golden(golden_dir, result, force_rewrite=force_rewrite)
        except UnusableGoldenError as exc:
            print(f"  {name}: unusable golden — {exc}")
            failures.append(f"  ERROR {name}: unusable golden — {exc}")
            continue
        if outcome.rewritten:
            rewritten += 1
        else:
            unchanged += 1
        summary = "written" if outcome.record is None else summarize_record(outcome.record)
        print(f"  {name}: {summary}")

    manifest_path = write_manifest(golden_dir, config_path)
    print(
        f"Golden update: {len(results)} pair(s) — {rewritten} rewritten, {unchanged} unchanged, "
        f"{len(failures)} errored. Goldens: {golden_dir}  Manifest: {manifest_path}"
    )
    for failure in failures:
        print(failure)
    return 1 if failures else 0


def _parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Bless golden KPI references for HiSim.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--golden-dir", type=Path, default=DEFAULT_GOLDEN_DIR)
    parser.add_argument("--results-root", type=Path, default=DEFAULT_RESULTS_ROOT)
    parser.add_argument("--repo-root", type=Path, default=DEFAULT_REPO_ROOT)
    parser.add_argument("--setup", dest="setup_id", default=None, help="Only bless this setup id.")
    parser.add_argument("--param", dest="param_id", default=None, help="Only bless this parameter-set id.")
    parser.add_argument(
        "--pairs",
        nargs="+",
        type=parse_pair,
        default=None,
        metavar="SETUP:PARAM",
        help="Bless exactly these pairs, in this order (a CI shard from golden_matrix.py --shards).",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=1,
        help="How many pairs run at once, each in a child process of its own (default 1).",
    )
    parser.add_argument(
        "--manifest-only", action="store_true", help="Only (re)write manifest.json from existing goldens."
    )
    parser.add_argument(
        "--force-rewrite",
        action="store_true",
        help=(
            "Write every fresh value verbatim instead of keeping stored values the gate accepts. "
            "Ignores the stored file entirely, so this is also how a retired KPI is removed and how "
            "a golden that has become unreadable, or is in the old flat form, is replaced."
        ),
    )
    add_lpg_source_argument(parser)
    parsed = parser.parse_args(argv)
    if parsed.jobs < 1:
        parser.error("--jobs must be at least 1")
    return parsed


if __name__ == "__main__":
    args = _parse_args()
    sys.exit(
        main(
            config_path=args.config,
            golden_dir=args.golden_dir,
            results_root=args.results_root,
            repo_root=args.repo_root,
            setup_id=args.setup_id,
            param_id=args.param_id,
            manifest_only=args.manifest_only,
            force_rewrite=args.force_rewrite,
            run_fn=functools.partial(run_all, jobs=args.jobs),
            pairs=args.pairs,
            lpg_source=args.lpg_source,
        )
    )
