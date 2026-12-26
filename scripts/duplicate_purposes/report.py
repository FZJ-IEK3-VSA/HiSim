"""Report rendering for the duplicate-purpose scanner.

The report ranks confirmed actionable duplicate clusters by merge value and cluster size with
ready-to-paste ``br create`` commands that follow the repository bead schema, separates
already-tracked and do-not-merge clusters so they never emit duplicate or harmful bead lines,
and then summarises certain clones, rejected pairs and unparsed verdicts. The scanner only
renders these commands in Markdown; it never creates a bead itself.
"""
from __future__ import annotations

import shlex
from typing import Dict, List, Optional, Sequence, Tuple

from scripts.duplicate_purposes.models import ArchitectureContext, CandidateCluster, CandidatePair, Verdict


class BeadAreaLabels:
    """Repository area labels and the source-path prefixes that select them.

    Each generated bead receives exactly one area label: the first specific prefix match across
    the cluster's source paths, falling back to a placeholder beside the valid label list when no
    path falls under a mapped directory.
    """

    #: Prefix-to-area mapping in the order checked.
    BY_PREFIX: Tuple[Tuple[str, str], ...] = (
        ("hisim/renovisor/", "renovisor"),
        ("hisim/economics/", "economics"),
        ("hisim/components/", "components"),
        ("hisim/component_trace/", "components"),
        ("hisim/energy_system/", "energy-systems"),
        ("hisim/config/", "energy-systems"),
        ("hisim/setup_rules/", "energy-systems"),
        ("hisim/postprocessing/", "postprocessing"),
        ("hisim/inputs/", "data"),
    )
    #: Placeholder emitted when no specific area prefix matches (never a retired label).
    FALLBACK: str = "<area>"
    #: Valid repository area labels from AGENTS.md, printed beside the placeholder.
    VALID_AREA_LABELS: Tuple[str, ...] = (
        "components",
        "economics",
        "energy-systems",
        "renovisor",
        "postprocessing",
        "data",
        "testing",
        "ci",
        "docs",
    )

    @classmethod
    def for_path(cls, path: str) -> str:
        """Return the area label for one repository-relative source path."""
        for prefix, label in cls.BY_PREFIX:
            if path.startswith(prefix):
                return label
        return cls.FALLBACK

    @classmethod
    def single_for_paths(cls, paths: Sequence[str]) -> str:
        """Return exactly one area label for a sequence of paths, picking the first specific area."""
        for path in paths:
            label = cls.for_path(path)
            if label != cls.FALLBACK:
                return label
        return cls.FALLBACK

    @classmethod
    def single_for_pair(cls, left_path: str, right_path: str) -> str:
        """Return exactly one area label for a pair of paths, preferring the left specific area."""
        return cls.single_for_paths((left_path, right_path))


class BeadCommandDefaults:
    """Fixed bead fields used when rendering a confirmed duplicate's ``br create`` line."""

    ISSUE_TYPE: str = "chore"
    PRIORITY: int = 3
    PARENT_ID: str = "hisim-repo-cleanup-o6a"
    DIFFICULTY_LABEL: str = "difficulty:medium"
    SOURCE_PREFIX: str = "Source: scripts/find_duplicate_purposes.py"


_MERGE_VALUE_RANK: Dict[Optional[str], int] = {
    "high": 0,
    "medium": 1,
    None: 2,
    "low": 3,
    "do_not_merge": 4,
}


def _cluster_bead_line(
    cluster: CandidateCluster,
    verdict: Verdict,
    context: Optional[ArchitectureContext] = None,
) -> str:
    """Return one ready-to-paste ``br create`` command consolidating all members of ``cluster``."""
    members = cluster.members
    if len(members) == 2:
        left, right = members
        title = f"Functions {left.qualname} and {right.qualname} have the same purpose and should merge into one"
    else:
        lead = members[0].qualname
        title = f"Consolidate {len(members)} duplicate functions around {lead} into one shared implementation"
    locations = ", ".join(member.location for member in members)
    member_details = " ".join(
        f"[{index}] {member.location} {member.qualname} -- {member.purpose}"
        for index, member in enumerate(members, start=1)
    )
    extra_parts: List[str] = []
    if verdict.merge_value:
        extra_parts.append(f"merge_value={verdict.merge_value}")
    if verdict.recommended_home:
        extra_parts.append(f"recommended_home={verdict.recommended_home}")
    if context is not None and context.merge_legality != "unknown":
        extra_parts.append(context.summary_line())
    extra_suffix = f" ({'; '.join(extra_parts)})" if extra_parts else ""
    description = (
        f"{BeadCommandDefaults.SOURCE_PREFIX}: confirmed duplicate cluster ({len(members)} functions) at {locations}. "
        f"{member_details} "
        f"Judge: same_purpose={verdict.same_purpose}, could_replace={verdict.could_replace}; "
        f"{verdict.reason}{extra_suffix}"
    )
    area_label = BeadAreaLabels.single_for_paths([member.path for member in members])
    area_flag = f"-l {BeadAreaLabels.FALLBACK}" if area_label == BeadAreaLabels.FALLBACK else f"-l {shlex.quote(area_label)}"
    label_arguments = " ".join(
        (
            area_flag,
            f"-l {shlex.quote(BeadCommandDefaults.DIFFICULTY_LABEL)}",
        )
    )
    command = (
        f"br create {shlex.quote(title)} -t {BeadCommandDefaults.ISSUE_TYPE} "
        f"-p {BeadCommandDefaults.PRIORITY} --parent {BeadCommandDefaults.PARENT_ID} "
        f"{label_arguments} -d {shlex.quote(description)}"
    )
    if area_label == BeadAreaLabels.FALLBACK:
        valid = ", ".join(BeadAreaLabels.VALID_AREA_LABELS)
        return f"# Replace <area> with one valid area label ({valid}):\n{command}"
    return command


def _cluster_heading(cluster: CandidateCluster) -> str:
    """Return a concise Markdown heading naming the cluster's member locations."""
    members = cluster.members
    if len(members) == 2:
        left, right = members
        return f"### `{left.location}` `{left.qualname}` and `{right.location}` `{right.qualname}`"
    lead = members[0]
    return f"### Cluster of {len(members)} functions ({cluster.pair_count} pairs) led by `{lead.location}` `{lead.qualname}`"


def _render_cluster_bullets(
    cluster: CandidateCluster,
    verdict: Verdict,
    context: Optional[ArchitectureContext],
) -> List[str]:
    """Render the descriptive metadata bullets for one confirmed cluster."""
    lines: List[str] = [_cluster_heading(cluster), ""]
    for index, member in enumerate(cluster.members, start=1):
        prefix = "Left" if len(cluster.members) == 2 and index == 1 else (
            "Right" if len(cluster.members) == 2 and index == 2 else f"Member {index}"
        )
        lines.append(f"- {prefix}: `{member.location}` `{member.qualname}` -- {member.purpose}")
    lines.append(
        f"- Match: {cluster.kind} ({len(cluster.members)} functions, {cluster.pair_count} pairs; "
        f"similarity ratio {cluster.max_similarity_ratio:.3f}; "
        f"signals: {', '.join(cluster.shared_signals) or 'none'})"
    )
    verdict_parts = [
        f"same purpose = {'yes' if verdict.same_purpose else 'no'}",
        f"could replace = {verdict.could_replace}",
    ]
    if verdict.merge_value:
        verdict_parts.append(f"merge value = {verdict.merge_value}")
    if verdict.recommended_home:
        verdict_parts.append(f"recommended home = `{verdict.recommended_home}`")
    if verdict.already_tracked_by:
        verdict_parts.append(f"already tracked by = `{verdict.already_tracked_by}`")
    lines.append(f"- Verdict: {'; '.join(verdict_parts)}")
    if context is not None and (context.merge_legality != "unknown" or context.already_tracked_beads):
        lines.append(f"- Architecture: {context.summary_line()}")
    lines.append(f"- Reason: {verdict.reason}")
    lines.append("")
    return lines


def render_cluster_report(
    judged: Sequence[Tuple[CandidateCluster, Verdict, Optional[ArchitectureContext]]],
) -> str:
    """Render the ranked Markdown report for judged candidate clusters.

    Confirmed actionable clusters are ranked by ``merge_value`` (``high`` > ``medium`` > ``low``)
    and descending member count, with one consolidated ``br create`` command per cluster. Clusters
    already tracked by an open bead or marked ``do_not_merge`` are listed separately without bead
    commands so they never inflate the backlog.
    """
    actionable: List[Tuple[CandidateCluster, Verdict, Optional[ArchitectureContext]]] = []
    already_tracked: List[Tuple[CandidateCluster, Verdict, Optional[ArchitectureContext]]] = []
    do_not_merge: List[Tuple[CandidateCluster, Verdict, Optional[ArchitectureContext]]] = []
    rejected: List[Tuple[CandidateCluster, Verdict, Optional[ArchitectureContext]]] = []
    unparsed: List[Tuple[CandidateCluster, Verdict, Optional[ArchitectureContext]]] = []

    for cluster, verdict, context in judged:
        if verdict.status == "confirmed":
            if verdict.already_tracked_by:
                already_tracked.append((cluster, verdict, context))
            elif verdict.merge_value == "do_not_merge" or (
                verdict.merge_value is None and context is not None and context.merge_legality == "cross_boundary_forbidden"
            ):
                do_not_merge.append((cluster, verdict, context))
            else:
                actionable.append((cluster, verdict, context))
        elif verdict.status == "rejected":
            rejected.append((cluster, verdict, context))
        else:
            unparsed.append((cluster, verdict, context))

    actionable.sort(
        key=lambda item: (
            _MERGE_VALUE_RANK.get(item[1].merge_value, 2),
            -len(item[0].members),
            item[0].members[0].path,
            item[0].members[0].line,
            item[0].members[0].qualname,
        )
    )
    clones = [
        (cluster, verdict, context)
        for cluster, verdict, context in judged
        if cluster.kind in {"identical_body", "mixed"}
    ]
    total_pairs = sum(cluster.pair_count for cluster, _verdict, _context in judged)
    rejected_pairs = sum(cluster.pair_count for cluster, _verdict, _context in rejected)

    lines: List[str] = [
        "# Duplicate-purpose report",
        "",
        f"- Candidate clusters: {len(judged)} (from {total_pairs} pairs)",
        f"- Confirmed duplicates (actionable): {len(actionable)}",
        f"- Already tracked by open beads: {len(already_tracked)}",
        f"- Confirmed same-purpose (do not merge): {len(do_not_merge)}",
        f"- Rejected clusters: {len(rejected)} ({rejected_pairs} pairs)",
        f"- Unparsed verdicts: {len(unparsed)}",
        f"- Certain clone clusters: {len(clones)}",
        "",
        "## Confirmed duplicates",
        "",
    ]
    if not actionable:
        lines.extend(["None.", ""])
    for cluster, verdict, context in actionable:
        lines.extend(_render_cluster_bullets(cluster, verdict, context))
        lines.extend(["```bash", _cluster_bead_line(cluster, verdict, context), "```", ""])

    if already_tracked:
        lines.extend(["## Already tracked by open beads", ""])
        for cluster, verdict, context in already_tracked:
            lines.extend(_render_cluster_bullets(cluster, verdict, context))

    if do_not_merge:
        lines.extend(["## Confirmed same-purpose (do not merge)", ""])
        for cluster, verdict, context in do_not_merge:
            lines.extend(_render_cluster_bullets(cluster, verdict, context))

    lines.extend(["## Certain clones", ""])
    if not clones:
        lines.extend(["None.", ""])
    for cluster, verdict, _context in clones:
        locations = ", ".join(f"`{member.location}` `{member.qualname}`" for member in cluster.members)
        note = "also confirmed above" if verdict.status == "confirmed" else f"verdict: {verdict.status}"
        lines.append(f"- {locations} (identical normalised body hash; {note})")
    if clones:
        lines.append("")

    lines.extend(["## Rejected pairs", "", f"{rejected_pairs} pairs judged as not the same purpose.", ""])
    if unparsed:
        lines.extend(["## Unparsed verdicts", ""])
        for cluster, verdict, _context in unparsed:
            locations = ", ".join(f"`{member.location}` `{member.qualname}`" for member in cluster.members)
            lines.append(f"- {locations}: {verdict.reason}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_report(judged: Sequence[Tuple[CandidatePair, Verdict]]) -> str:
    """Render the Markdown report for judged candidate pairs (wraps :func:`render_cluster_report`)."""
    clustered = [(CandidateCluster.from_pair(pair), verdict, None) for pair, verdict in judged]
    return render_cluster_report(clustered)
