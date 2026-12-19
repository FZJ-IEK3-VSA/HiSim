"""Report rendering for the duplicate-purpose scanner.

The report lists confirmed duplicates first with ready-to-paste ``br create`` commands that
follow the repository bead schema, then certain clones and the rejected-pair count. The scanner
only renders these commands in the Markdown file; it never creates a bead itself.
"""
from __future__ import annotations

import shlex
from typing import List, Sequence, Tuple

from scripts.duplicate_purposes.models import CandidatePair, Verdict


class BeadAreaLabels:
    """Repository area labels and the source-path prefixes that select them.

    Each generated bead receives exactly one area label: the prefix match for the left function's
    path, falling back to the right function's specific area when the left path falls outside the
    mapped directories, and finally to the generic cleanup area.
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
    def single_for_pair(cls, left_path: str, right_path: str) -> str:
        """Return exactly one area label for a pair of paths, preferring the left specific area.

        When both functions map to the same area that label is used. If the left path has only
        the generic fallback and the right path has a specific area, the right area is used so
        the emitted bead remains in the repository's area vocabulary.
        """
        left_label = cls.for_path(left_path)
        right_label = cls.for_path(right_path)
        if left_label == right_label:
            return left_label
        if left_label != cls.FALLBACK:
            return left_label
        return right_label


class BeadCommandDefaults:
    """Fixed bead fields used when rendering a confirmed duplicate's ``br create`` line."""

    ISSUE_TYPE: str = "chore"
    PRIORITY: int = 3
    PARENT_ID: str = "hisim-repo-cleanup-o6a"
    DIFFICULTY_LABEL: str = "difficulty:medium"
    SOURCE_PREFIX: str = "Source: scripts/find_duplicate_purposes.py"


def _bead_line(pair: CandidatePair, verdict: Verdict) -> str:
    """Return one ready-to-paste ``br create`` command for a confirmed duplicate pair.

    The command carries exactly one area label, one difficulty label, the cleanup parent and P3
    priority, and a description that starts with a ``Source:`` line naming the scanner script.

    Args:
        pair: The confirmed candidate pair.
        verdict: The judge verdict confirming the shared purpose.

    Returns:
        A shell-quoted ``br create`` command line.
    """
    left = pair.left
    right = pair.right
    title = f"Functions {left.qualname} and {right.qualname} have the same purpose and should merge into one"
    description = (
        f"{BeadCommandDefaults.SOURCE_PREFIX}: confirmed duplicate at {left.location} and {right.location}. "
        f"Left: {left.location} {left.qualname} -- {left.purpose} "
        f"Right: {right.location} {right.qualname} -- {right.purpose} "
        f"Judge: same_purpose={verdict.same_purpose}, could_replace={verdict.could_replace}; {verdict.reason}"
    )
    area_label = BeadAreaLabels.single_for_pair(left.path, right.path)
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


def render_report(judged: Sequence[Tuple[CandidatePair, Verdict]]) -> str:
    """Render the Markdown report with confirmed duplicates, clones, rejected count and bead lines.

    Confirmed duplicates are listed first with both locations, purpose sentences, match evidence,
    verdict and a ready-to-paste bead command; certain clones follow and rejected pairs are then
    summarised as a count, with unparsed verdicts listed separately.

    Args:
        judged: Candidate pairs paired with their judge verdicts.

    Returns:
        The complete Markdown report text ending with a newline.
    """
    confirmed = [(pair, verdict) for pair, verdict in judged if verdict.status == "confirmed"]
    rejected = [(pair, verdict) for pair, verdict in judged if verdict.status == "rejected"]
    unparsed = [(pair, verdict) for pair, verdict in judged if verdict.status == "unparsed"]
    clones = [(pair, verdict) for pair, verdict in judged if pair.kind == "identical_body"]
    lines: List[str] = [
        "# Duplicate-purpose report",
        "",
        f"- Candidate pairs: {len(judged)}",
        f"- Confirmed duplicates: {len(confirmed)}",
        f"- Rejected pairs: {len(rejected)}",
        f"- Unparsed verdicts: {len(unparsed)}",
        f"- Certain clones: {len(clones)}",
        "",
        "## Confirmed duplicates",
        "",
    ]
    if not confirmed:
        lines.extend(["None.", ""])
    for pair, verdict in confirmed:
        left = pair.left
        right = pair.right
        lines.extend(
            [
                f"### `{left.location}` `{left.qualname}` and `{right.location}` `{right.qualname}`",
                "",
                f"- Left: `{left.location}` `{left.qualname}` -- {left.purpose}",
                f"- Right: `{right.location}` `{right.qualname}` -- {right.purpose}",
                f"- Match: {pair.kind} (similarity ratio {pair.similarity_ratio:.3f}; "
                f"signals: {', '.join(pair.shared_signals) or 'none'})",
                f"- Verdict: same purpose = {'yes' if verdict.same_purpose else 'no'}; "
                f"could replace = {verdict.could_replace}",
                f"- Reason: {verdict.reason}",
                "",
                "```bash",
                _bead_line(pair, verdict),
                "```",
                "",
            ]
        )
    lines.extend(["## Certain clones", ""])
    if not clones:
        lines.extend(["None.", ""])
    for pair, verdict in clones:
        left = pair.left
        right = pair.right
        note = "also confirmed above" if verdict.status == "confirmed" else f"verdict: {verdict.status}"
        lines.append(
            f"- `{left.location}` `{left.qualname}` and `{right.location}` `{right.qualname}` "
            f"(identical normalised body hash; {note})"
        )
    if clones:
        lines.append("")
    lines.extend(["## Rejected pairs", "", f"{len(rejected)} pairs judged as not the same purpose.", ""])
    if unparsed:
        lines.extend(["## Unparsed verdicts", ""])
        for pair, verdict in unparsed:
            lines.append(
                f"- `{pair.left.location}` `{pair.left.qualname}` and `{pair.right.location}` "
                f"`{pair.right.qualname}`: {verdict.reason}"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
