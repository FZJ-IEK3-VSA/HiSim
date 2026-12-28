#!/usr/bin/env python3
"""Find functions under ``hisim/`` whose first docstring sentences state the same purpose.

This is the on-demand implementation of the duplicate-purpose check in
``system_docs/coding_style.md`` (DRY and purpose sentence, code rule 11). It runs in three
stages, each reading the previous stage's file so a stage can be repeated alone::

    python scripts/find_duplicate_purposes.py extract --out-dir results/find_duplicate_purposes
    python scripts/find_duplicate_purposes.py candidates --out-dir results/find_duplicate_purposes
    python scripts/find_duplicate_purposes.py judge --out-dir results/find_duplicate_purposes

Outputs default to ``results/find_duplicate_purposes/`` under the repository root, which the
script creates automatically. Each stage also accepts ``--out-dir DIR`` instead of ``--out PATH``,
in which case it writes its default file name (``purposes.jsonl``, ``candidates.jsonl`` or
``report.md``) into ``DIR``. The script writes only into that output directory and refuses an
output path inside ``hisim/``. It creates no bead: the report contains ready-to-paste
``br create`` lines for a person or an agent to review and run.

Stage 1, ``extract``, parses tracked Python files under ``hisim/`` with ``ast`` and writes one JSON
line per documented function or method: its location, signature, first docstring sentence,
number of code lines, source text, a hash of its body with local names normalised, and a
``skip_reason`` when the function is deliberately excluded from candidate search. Dunder
methods, component lifecycle hooks, default-connection builders, cost/KPI/report hooks and
``@preset``/``@constructor`` builders are emitted with a reason rather than dropped, so they
remain inspectable; functions without a docstring are counted in the summary. A file that cannot
be read or parsed fails the stage with an error naming the file.

Stage 2, ``candidates``, lists deterministic candidate pairs without any model, ignoring records
that carry a ``skip_reason``. Pairs with the same normalised body hash are certain clones. Pairs
whose purpose sentences have a token-set Jaccard similarity ratio at or above
``--similarity-threshold-ratio`` (default 0.8, tuned on this repository) and that share a
parameter count, a return annotation or a function name are similar-purpose candidates.
Overrides and their base methods are dropped.

Stage 3, ``judge``, sends both functions' source and docstrings to an OpenAI-compatible chat
completions endpoint and asks for a fixed JSON verdict. Set ``HISIM_DUPLICATE_JUDGE_URL`` to the
endpoint (a base URL or a full ``/v1/chat/completions`` URL) and
``HISIM_DUPLICATE_JUDGE_MODEL`` to the model name; ``HISIM_DUPLICATE_JUDGE_API_KEY`` is sent as a
Bearer token when set. The local model server costs no tokens; the judge stage sends source code
to whichever endpoint is configured. Verdicts are cached by the hash of both sources in
``judge_cache.json`` beside the report, so a re-run only judges new or changed pairs. A response
that is not the requested JSON shape is recorded as ``unparsed`` and never guessed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence

# The repository root goes on the import path before the helper package is imported: the script
# is run as a file from a checkout, where only its own directory is on the path, and it is also
# imported by tests as ``scripts.find_duplicate_purposes`` with the root already importable.
_REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
if str(_REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPOSITORY_ROOT))

from scripts.chat_client import ChatClientError  # noqa: E402  # pylint: disable=wrong-import-position
from scripts.duplicate_purposes.candidates import candidate_pairs, cluster_candidates  # noqa: E402  # pylint: disable=wrong-import-position
from scripts.duplicate_purposes.context import ModuleGraphPolicy, OpenBeadIndex, build_architecture_context  # noqa: E402  # pylint: disable=wrong-import-position
from scripts.duplicate_purposes.extract import extract_purposes  # noqa: E402  # pylint: disable=wrong-import-position
from scripts.duplicate_purposes.judge import cluster_source_hash, judge_clusters, load_cache, pair_source_hash, request_cluster_verdict, request_verdict, write_cache  # noqa: E402  # pylint: disable=wrong-import-position
from scripts.duplicate_purposes.models import (  # noqa: E402  # pylint: disable=wrong-import-position
    ArchitectureContext,
    CandidateCluster,
    CandidatePair,
    CliDefaults,
    DuplicatePurposeError,
    ExtractionDefaults,
    FunctionPurpose,
    JsonObject,
    JsonValue,
    JudgeConfigurationError,
    JudgeEnvironment,
    JudgeSettings,
    Verdict,
    as_json_object,
)
from scripts.duplicate_purposes.report import render_cluster_report, render_report  # noqa: E402  # pylint: disable=wrong-import-position

__all__ = [
    "ArchitectureContext",
    "CandidateCluster",
    "CandidatePair",
    "DuplicatePurposeError",
    "FunctionPurpose",
    "JudgeConfigurationError",
    "JudgeSettings",
    "Verdict",
    "candidate_pairs",
    "cluster_candidates",
    "cluster_source_hash",
    "extract_purposes",
    "main",
    "pair_source_hash",
    "render_cluster_report",
    "render_report",
    "request_cluster_verdict",
    "request_verdict",
    "write_cache",
]


def _guard_output_path(path: Path, root: Path, package: str = ExtractionDefaults.PACKAGE) -> None:
    """Refuse an output path inside the package directory being searched.

    Args:
        path: Candidate output path given by the caller or derived from the defaults.
        root: Repository root containing the scanned package.
        package: Package directory name under ``root`` being scanned.

    Raises:
        DuplicatePurposeError: If the resolved output path is inside ``<root>/<package>``.
    """
    resolved = path.resolve()
    package_root = (root / package).resolve()
    if resolved.is_relative_to(package_root):
        raise DuplicatePurposeError(f"refusing to write output inside {package_root}: {path}")


def write_jsonl(path: Path, records: Iterable[Mapping[str, JsonValue]]) -> None:
    """Write records as deterministic JSON lines, creating the parent directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> List[JsonObject]:
    """Read a JSON-lines file into a list of JSON objects, naming malformed input.

    Blank lines are ignored; every non-blank line must be a valid JSON object so a corrupt stage
    file fails the stage rather than silently dropping a record.

    Args:
        path: Input file such as ``purposes.jsonl`` or ``candidates.jsonl``.

    Returns:
        The parsed JSON objects in file order.

    Raises:
        DuplicatePurposeError: If the file cannot be read, a line is not valid JSON, or a line is
            not a JSON object.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise DuplicatePurposeError(f"cannot read {path}: {error}") from error
    records: List[JsonObject] = []
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            value: object = json.loads(line)
        except json.JSONDecodeError as error:
            raise DuplicatePurposeError(f"{path}:{line_number} is not valid JSON: {error}") from error
        records.append(dict(as_json_object(value, f"{path}:{line_number}")))
    return records


def _default_output_directory(root: Path) -> Path:
    """Return the repository results subdirectory used for default outputs and cache."""
    return root / ExtractionDefaults.OUTPUT_DIRECTORY


def _resolve_output_path(
    out_argument: Optional[str],
    out_dir_argument: Optional[str],
    default_name: str,
    root: Path,
    package: str = ExtractionDefaults.PACKAGE,
) -> Path:
    """Resolve the stage output path from ``--out`` or ``--out-dir`` and guard it."""
    if out_argument and out_dir_argument:
        raise DuplicatePurposeError("give either --out or --out-dir, not both")
    if out_argument:
        path = Path(out_argument)
    elif out_dir_argument:
        path = Path(out_dir_argument) / default_name
    else:
        path = _default_output_directory(root) / default_name
    _guard_output_path(path, root, package=package)
    return path


def _resolve_input_path(
    input_argument: Optional[str],
    out_argument: Optional[str],
    out_dir_argument: Optional[str],
    default_name: str,
    root: Path,
) -> Path:
    """Resolve a stage input path from ``--in``, beside ``--out``/``--out-dir``, or the results directory.

    An explicit ``--in`` wins; otherwise the previous stage's default file is taken from ``--out-dir``
    or the parent of ``--out`` when given, or from the repository results directory when neither is set.
    """
    if input_argument:
        return Path(input_argument)
    if out_dir_argument:
        return Path(out_dir_argument) / default_name
    if out_argument:
        return Path(out_argument).parent / default_name
    return _default_output_directory(root) / default_name


def _add_output_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the ``--out``, ``--out-dir`` and ``--root`` options shared by every stage parser."""
    parser.add_argument("--out", default=None, help="output file path")
    parser.add_argument("--out-dir", default=None, help="directory for the stage's default output file and cache")
    parser.add_argument(
        "--root",
        type=Path,
        default=_REPOSITORY_ROOT,
        help=f"repository root holding the package (default: {_REPOSITORY_ROOT})",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser with the extract, candidates and judge subcommands.

    The help text names the environment variables of the judge stage and warns that it sends
    source code to that endpoint while writing only into the output directory.
    """
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        epilog=(
            "The judge stage sends function source code to the endpoint named by "
            f"{JudgeEnvironment.URL_VARIABLE} and {JudgeEnvironment.MODEL_VARIABLE}. "
            "It writes only into the output directory and never creates a bead."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    extract_parser = subparsers.add_parser("extract", help="extract functions' purpose sentences and body hashes")
    _add_output_arguments(extract_parser)
    extract_parser.add_argument(
        "--package",
        default=ExtractionDefaults.PACKAGE,
        help=f"package directory under --root to scan (default: {ExtractionDefaults.PACKAGE})",
    )

    candidates_parser = subparsers.add_parser("candidates", help="list deterministic candidate duplicate pairs")
    _add_output_arguments(candidates_parser)
    candidates_parser.add_argument("--in", dest="input_path", default=None, help="input purposes JSON-lines file")
    candidates_parser.add_argument(
        "--similarity-threshold-ratio",
        dest="similarity_threshold_ratio",
        type=float,
        default=CliDefaults.SIMILARITY_THRESHOLD_RATIO,
        help=f"dimensionless Jaccard similarity ratio threshold for similar purpose sentences "
        f"(default: {CliDefaults.SIMILARITY_THRESHOLD_RATIO})",
    )

    judge_parser = subparsers.add_parser(
        "judge",
        help="judge candidate pairs with an OpenAI-compatible endpoint and write the Markdown report",
    )
    _add_output_arguments(judge_parser)
    judge_parser.add_argument("--in", dest="input_path", default=None, help="input candidates JSON-lines file")
    judge_parser.add_argument(
        "--timeout-in-seconds",
        dest="timeout_in_seconds",
        type=float,
        default=JudgeEnvironment.DEFAULT_TIMEOUT_IN_SECONDS,
        help=f"HTTP timeout in seconds (default: {JudgeEnvironment.DEFAULT_TIMEOUT_IN_SECONDS})",
    )
    judge_parser.add_argument(
        "--workers",
        dest="workers",
        type=int,
        default=JudgeEnvironment.DEFAULT_WORKER_COUNT,
        help=f"concurrent HTTP judge workers (default: {JudgeEnvironment.DEFAULT_WORKER_COUNT})",
    )
    judge_parser.add_argument(
        "--temperature",
        dest="temperature",
        type=float,
        default=None,
        help=f"sampling temperature (default: {JudgeEnvironment.TEMPERATURE_VARIABLE} or {JudgeEnvironment.DEFAULT_TEMPERATURE})",
    )
    judge_parser.add_argument(
        "--top-p",
        dest="top_p",
        type=float,
        default=None,
        help=f"nucleus sampling top_p (default: {JudgeEnvironment.TOP_P_VARIABLE} or {JudgeEnvironment.DEFAULT_TOP_P})",
    )
    judge_parser.add_argument(
        "--max-tokens",
        dest="max_tokens",
        type=int,
        default=None,
        help=f"completion token budget (default: {JudgeEnvironment.MAX_TOKENS_VARIABLE} or {JudgeEnvironment.DEFAULT_MAX_TOKENS})",
    )
    judge_parser.add_argument(
        "--no-cluster",
        dest="no_cluster",
        action="store_true",
        help="judge every candidate pair individually instead of collapsing clone families into clusters",
    )
    return parser


def run_extract(args: argparse.Namespace) -> int:
    """Run the extract stage, writing ``purposes.jsonl`` and printing the summary counts.

    The printed summary includes the number of files parsed, function definitions found,
    documented functions extracted, functions without a docstring and each skip reason's count.

    Args:
        args: Parsed command-line arguments for the extract subcommand.

    Returns:
        Process exit code zero on success.
    """
    root: Path = args.root.resolve()
    output_path = _resolve_output_path(args.out, args.out_dir, ExtractionDefaults.PURPOSES_FILE, root, package=args.package)
    records, summary = extract_purposes(root, args.package)
    write_jsonl(output_path, (record.to_dict() for record in records))
    print(
        f"Extracted {summary.extracted} functions from {summary.files} files "
        f"({summary.functions} definitions, {summary.without_docstring} without a docstring)."
    )
    if summary.skipped_by_rule:
        skipped = ", ".join(f"{reason}: {count}" for reason, count in summary.skipped_by_rule.items())
        print(f"Skipped by rule: {skipped}.")
    print(f"Wrote {output_path}.")
    return 0


def run_candidates(args: argparse.Namespace) -> int:
    """Run the candidates stage, reading purposes and writing deterministic candidate pairs.

    The stage writes the sorted candidates JSON-lines file and prints the number of pairs by kind
    and the similarity threshold ratio used.

    Args:
        args: Parsed command-line arguments for the candidates subcommand.

    Returns:
        Process exit code zero on success.
    """
    root: Path = args.root.resolve()
    output_path = _resolve_output_path(args.out, args.out_dir, ExtractionDefaults.CANDIDATES_FILE, root)
    input_path = _resolve_input_path(
        args.input_path, args.out, args.out_dir, ExtractionDefaults.PURPOSES_FILE, root
    )
    if input_path.resolve() == output_path.resolve():
        raise DuplicatePurposeError(f"refusing to overwrite input file {input_path} with output")
    records = [FunctionPurpose.from_dict(item) for item in read_jsonl(input_path)]
    pairs = candidate_pairs(records, similarity_threshold_ratio=args.similarity_threshold_ratio)
    write_jsonl(output_path, (pair.to_dict() for pair in pairs))
    clone_count = sum(1 for pair in pairs if pair.kind == "identical_body")
    similar_count = len(pairs) - clone_count
    print(
        f"Found {len(pairs)} candidate pairs from {len(records)} functions "
        f"({clone_count} identical-body clones, {similar_count} similar-purpose pairs at "
        f"similarity threshold ratio {args.similarity_threshold_ratio})."
    )
    print(f"Wrote {output_path}.")
    return 0


def run_judge(args: argparse.Namespace) -> int:
    """Run the judge stage, caching verdicts by source hash and writing the Markdown report.

    Every candidate pair uses a cached verdict when its source hash is present and otherwise
    calls the configured endpoint with the requested timeout, updating the cache after each new
    verdict so an interrupted run keeps the work already paid for. The final report and cache are
    written into the output directory, and the printed summary counts new, cached, confirmed,
    rejected and unparsed verdicts.

    Args:
        args: Parsed command-line arguments for the judge subcommand.

    Returns:
        Process exit code zero on success.

    Raises:
        JudgeConfigurationError: If the endpoint or model environment variable is missing.
        ChatClientError: If the endpoint gives no usable answer or the verdict cache cannot be read.
    """
    settings = JudgeSettings.from_environment(
        os.environ,
        temperature=args.temperature,
        top_p=args.top_p,
        max_tokens=args.max_tokens,
    )
    root: Path = args.root.resolve()
    output_path = _resolve_output_path(args.out, args.out_dir, ExtractionDefaults.REPORT_FILE, root)
    input_path = _resolve_input_path(
        args.input_path, args.out, args.out_dir, ExtractionDefaults.CANDIDATES_FILE, root
    )
    if input_path.resolve() == output_path.resolve():
        raise DuplicatePurposeError(f"refusing to overwrite input file {input_path} with output")
    pairs = [CandidatePair.from_dict(item) for item in read_jsonl(input_path)]
    clusters = [CandidateCluster.from_pair(pair) for pair in pairs] if args.no_cluster else cluster_candidates(pairs)
    graph_policy = ModuleGraphPolicy.from_root(root)
    bead_index = OpenBeadIndex.from_root(root)
    items = [
        (cluster, build_architecture_context(cluster.members, graph_policy, bead_index))
        for cluster in clusters
    ]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path = output_path.parent / ExtractionDefaults.CACHE_FILE
    cache: Dict[str, Verdict] = load_cache(cache_path)
    judged, judged_now, cached_now = judge_clusters(
        settings,
        items,
        cache,
        cache_path,
        timeout_in_seconds=args.timeout_in_seconds,
        worker_count=args.workers,
    )
    report = render_cluster_report(judged)
    output_path.write_text(report, encoding="utf-8")
    confirmed = sum(1 for _cluster, verdict, _context in judged if verdict.status == "confirmed")
    rejected = sum(1 for _cluster, verdict, _context in judged if verdict.status == "rejected")
    unparsed = sum(1 for _cluster, verdict, _context in judged if verdict.status == "unparsed")
    print(
        f"Judged {len(clusters)} clusters from {len(pairs)} pairs ({judged_now} new, {cached_now} cached, "
        f"workers={args.workers}): {confirmed} confirmed, {rejected} rejected, {unparsed} unparsed."
    )
    if cache_path.exists():
        print(f"Wrote {output_path} and cache {cache_path}.")
    else:
        print(f"Wrote {output_path}.")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the requested stage and return the process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "extract": run_extract,
        "candidates": run_candidates,
        "judge": run_judge,
    }
    try:
        return handlers[args.command](args)
    except (DuplicatePurposeError, ChatClientError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
