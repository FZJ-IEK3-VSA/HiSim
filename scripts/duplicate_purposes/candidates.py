"""Deterministic candidate-pair stage for the duplicate-purpose scanner.

The candidates stage pairs functions with identical normalised bodies and purpose sentences whose
token-set Jaccard similarity ratio reaches the configured threshold. No model is called here, so
two runs over the same records produce the same sorted candidate file.
"""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Dict, FrozenSet, Iterable, List, Sequence, Set, Tuple

from scripts.duplicate_purposes.models import (
    CandidateCluster,
    CandidatePair,
    CliDefaults,
    DuplicatePurposeError,
    FunctionPurpose,
    PurposeText,
)


def _record_identity(record: FunctionPurpose) -> Tuple[str, int, str, str]:
    """Return the deterministic sort key of a function record."""
    return (record.path, record.line, record.qualname, record.module)


def _same_class_hierarchy(left: FunctionPurpose, right: FunctionPurpose) -> bool:
    """Return whether two methods stand in an ancestor/descendant class relationship.

    An override and the method it overrides intentionally share a purpose and are not duplicate
    candidates, so pairs within one inheritance chain are dropped before judging.
    """
    if not left.class_name or not right.class_name:
        return False
    if left.class_name == right.class_name:
        return False
    return left.class_name in right.class_ancestors or right.class_name in left.class_ancestors


def _shared_signals(left: FunctionPurpose, right: FunctionPurpose) -> Tuple[str, ...]:
    """Return which structural signals a pair of function records shares.

    The candidate rule requires at least one of equal parameter count, equal return annotation or
    equal function name beside the purpose-sentence similarity ratio.
    """
    signals: List[str] = []
    if left.parameter_count == right.parameter_count:
        signals.append("parameter_count")
    if left.return_annotation == right.return_annotation:
        signals.append("return_annotation")
    if left.function_name == right.function_name:
        signals.append("function_name")
    return tuple(signals)


def _similar_pairs(
    ordered: Sequence[FunctionPurpose],
    token_sets: Sequence[FrozenSet[str]],
    similarity_threshold_ratio: float,
) -> Iterable[Tuple[int, int, float]]:
    """Yield index pairs and their Jaccard similarity ratio that reach the threshold.

    For positive thresholds an inverted token index generates only pairs sharing at least one
    token; a non-positive threshold compares every pair so the threshold semantics stay simple.
    """
    if similarity_threshold_ratio <= 0:
        for left_index in range(len(ordered)):
            for right_index in range(left_index + 1, len(ordered)):
                similarity_ratio = PurposeText.jaccard(token_sets[left_index], token_sets[right_index])
                if similarity_ratio >= similarity_threshold_ratio:
                    yield left_index, right_index, similarity_ratio
        return
    token_index: Dict[str, List[int]] = defaultdict(list)
    for index, tokens in enumerate(token_sets):
        for token in tokens:
            token_index[token].append(index)
    candidate_indices: Set[Tuple[int, int]] = set()
    for indices in token_index.values():
        for position, left_index in enumerate(indices):
            left_size = len(token_sets[left_index])
            for right_index in indices[position + 1 :]:
                right_size = len(token_sets[right_index])
                larger = max(left_size, right_size)
                if larger == 0 or (min(left_size, right_size) / larger) < similarity_threshold_ratio:
                    continue
                candidate_indices.add((left_index, right_index))
    for left_index, right_index in candidate_indices:
        similarity_ratio = PurposeText.jaccard(token_sets[left_index], token_sets[right_index])
        if similarity_ratio >= similarity_threshold_ratio:
            yield left_index, right_index, similarity_ratio


def candidate_pairs(
    records: Sequence[FunctionPurpose],
    similarity_threshold_ratio: float = CliDefaults.SIMILARITY_THRESHOLD_RATIO,
) -> List[CandidatePair]:
    """Return deterministic candidate pairs of identical bodies or similar purpose sentences.

    Records carrying a skip reason are ignored, identical normalised body hashes become certain
    clones, and similar purpose sentences become candidates only when they also share a parameter
    count, return annotation or function name. Pairs inside one class hierarchy are dropped and
    the result is sorted by both function identities.

    Args:
        records: Function records produced by the extract stage.
        similarity_threshold_ratio: Dimensionless token-set Jaccard similarity ratio from 0 to 1
            that a similar-purpose pair must reach.

    Returns:
        The sorted candidate pairs, with identical-body pairs taking precedence over a similar
        purpose match for the same two functions.
    """
    if not math.isfinite(similarity_threshold_ratio) or not 0.0 <= similarity_threshold_ratio <= 1.0:
        raise DuplicatePurposeError(
            f"similarity_threshold_ratio must be a finite number in [0, 1], got {similarity_threshold_ratio}"
        )
    eligible = [record for record in records if not record.skip_reason]
    ordered = sorted(eligible, key=_record_identity)
    token_sets = [PurposeText.tokens(record.purpose) for record in ordered]
    pairs: Dict[Tuple[int, int], CandidatePair] = {}

    clones_by_hash: Dict[str, List[int]] = defaultdict(list)
    for index, record in enumerate(ordered):
        if record.body_hash:
            clones_by_hash[record.body_hash].append(index)
    for indices in clones_by_hash.values():
        for position, left_index in enumerate(indices):
            for right_index in indices[position + 1 :]:
                left = ordered[left_index]
                right = ordered[right_index]
                if _same_class_hierarchy(left, right):
                    continue
                pairs[(left_index, right_index)] = CandidatePair(
                    left=left,
                    right=right,
                    kind="identical_body",
                    similarity_ratio=PurposeText.jaccard(token_sets[left_index], token_sets[right_index]),
                    shared_signals=("identical_body",),
                )

    for left_index, right_index, similarity_ratio in _similar_pairs(ordered, token_sets, similarity_threshold_ratio):
        if (left_index, right_index) in pairs:
            continue
        left = ordered[left_index]
        right = ordered[right_index]
        if _same_class_hierarchy(left, right):
            continue
        signals = _shared_signals(left, right)
        if not signals:
            continue
        pairs[(left_index, right_index)] = CandidatePair(
            left=left,
            right=right,
            kind="similar_purpose",
            similarity_ratio=similarity_ratio,
            shared_signals=signals,
        )
    return sorted(pairs.values(), key=_candidate_identity)


def _candidate_identity(pair: CandidatePair) -> Tuple[str, int, str, str, int, str]:
    """Return the deterministic sort key of a candidate pair."""
    return (
        pair.left.path,
        pair.left.line,
        pair.left.qualname,
        pair.right.path,
        pair.right.line,
        pair.right.qualname,
    )


def cluster_candidates(pairs: Sequence[CandidatePair]) -> List[CandidateCluster]:
    """Collapse pairwise candidate edges into connected clusters via deterministic union-find.

    A clone family of ``k`` copies produces ``k * (k - 1) / 2`` pairwise candidates; collapsing
    connected components lets the judge evaluate the whole family once and emit one consolidated
    refactoring proposal instead of conflicting pairwise beads.

    Args:
        pairs: Candidate pairs emitted by :func:`candidate_pairs` or read from ``candidates.jsonl``.

    Returns:
        Clusters ordered by descending member count, then by the first member's identity.
    """
    if not pairs:
        return []
    records_by_key: Dict[Tuple[str, int, str, str], FunctionPurpose] = {}
    parent: Dict[Tuple[str, int, str, str], Tuple[str, int, str, str]] = {}

    def find(key: Tuple[str, int, str, str]) -> Tuple[str, int, str, str]:
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    def union(left_key: Tuple[str, int, str, str], right_key: Tuple[str, int, str, str]) -> None:
        left_root = find(left_key)
        right_root = find(right_key)
        if left_root == right_root:
            return
        if left_root < right_root:
            parent[right_root] = left_root
        else:
            parent[left_root] = right_root

    for pair in pairs:
        left_key = _record_identity(pair.left)
        right_key = _record_identity(pair.right)
        records_by_key.setdefault(left_key, pair.left)
        records_by_key.setdefault(right_key, pair.right)
        parent.setdefault(left_key, left_key)
        parent.setdefault(right_key, right_key)
        union(left_key, right_key)

    members_by_root: Dict[Tuple[str, int, str, str], List[FunctionPurpose]] = defaultdict(list)
    for key in sorted(records_by_key):
        members_by_root[find(key)].append(records_by_key[key])

    kinds_by_root: Dict[Tuple[str, int, str, str], Set[str]] = defaultdict(set)
    signals_by_root: Dict[Tuple[str, int, str, str], Set[str]] = defaultdict(set)
    max_sim_by_root: Dict[Tuple[str, int, str, str], float] = defaultdict(float)
    pair_count_by_root: Dict[Tuple[str, int, str, str], int] = defaultdict(int)

    for pair in pairs:
        root = find(_record_identity(pair.left))
        kinds_by_root[root].add(pair.kind)
        signals_by_root[root].update(pair.shared_signals)
        max_sim_by_root[root] = max(max_sim_by_root[root], pair.similarity_ratio)
        pair_count_by_root[root] += 1

    clusters: List[CandidateCluster] = []
    for root, members in members_by_root.items():
        kinds = kinds_by_root[root]
        if kinds == {"identical_body"}:
            kind = "identical_body"
        elif kinds == {"similar_purpose"}:
            kind = "similar_purpose"
        else:
            kind = "mixed"
        clusters.append(
            CandidateCluster(
                members=tuple(members),
                kind=kind,
                max_similarity_ratio=max_sim_by_root[root],
                shared_signals=tuple(sorted(signals_by_root[root])),
                pair_count=pair_count_by_root[root],
            )
        )
    return sorted(clusters, key=lambda cluster: (-len(cluster.members), _record_identity(cluster.members[0])))
