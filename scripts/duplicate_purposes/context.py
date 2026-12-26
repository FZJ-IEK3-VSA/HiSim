"""Repository architecture and open-bead context for duplicate-purpose judging.

Loads ``system_docs/module_graph.yaml`` (when present) to assess whether consolidating a cluster
is directly allowed, requires lifting to a shared lower module group, or crosses a forbidden
boundary, and loads open beads from ``.beads/issues.jsonl`` so already-tracked cleanups are
flagged instead of re-proposed.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

import yaml

from scripts.duplicate_purposes.models import ArchitectureContext, FunctionPurpose


class ContextDefaults:
    """Default repository-relative files and matching rules for architecture context."""

    MODULE_GRAPH_FILE: str = "system_docs/module_graph.yaml"
    BEADS_FILE: str = ".beads/issues.jsonl"
    #: Minimum character length for a bare function name to match an open bead without path context.
    MIN_SYMBOL_MATCH_LENGTH: int = 6
    #: Generic method/helper names too common to match an open bead by name alone.
    GENERIC_SYMBOLS: FrozenSet[str] = frozenset(
        {
            "helper",
            "method",
            "render",
            "update",
            "values",
            "result",
            "results",
            "config",
            "default",
            "validate",
            "compute",
            "calculate",
            "process",
            "convert",
            "format",
            "create",
            "delete",
            "remove",
            "append",
            "extend",
            "wrapper",
        }
    )


@dataclass(frozen=True)
class _OpenBead:
    """Minimal searchable view of one open bead from ``.beads/issues.jsonl``."""

    bead_id: str
    title: str
    haystack_lower: str


class ModuleGraphPolicy:
    """Longest-prefix module-group resolver and merge-legality classifier from ``module_graph.yaml``."""

    def __init__(
        self,
        prefix_to_group: Sequence[Tuple[str, str]],
        may_import: Mapping[str, FrozenSet[str]],
        excluded: FrozenSet[str] = frozenset(),
    ) -> None:
        """Store sorted module prefixes (longest first) and allowed import edges."""
        self._prefix_to_group = tuple(sorted(prefix_to_group, key=lambda item: (-len(item[0]), item[0])))
        self._may_import = dict(may_import)
        self._excluded = excluded

    @classmethod
    def empty(cls) -> "ModuleGraphPolicy":
        """Return an empty policy used when no ``module_graph.yaml`` exists under ``--root``."""
        return cls((), {}, frozenset())

    @classmethod
    def from_root(cls, root: Path) -> "ModuleGraphPolicy":
        """Load ``system_docs/module_graph.yaml`` under ``root``, returning empty when absent."""
        graph_path = root / ContextDefaults.MODULE_GRAPH_FILE
        if not graph_path.is_file():
            return cls.empty()
        raw = yaml.safe_load(graph_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return cls.empty()
        raw_groups = raw.get("groups")
        if not isinstance(raw_groups, dict):
            return cls.empty()
        prefixes: List[Tuple[str, str]] = []
        may_import: Dict[str, FrozenSet[str]] = {}
        for group_name, spec in raw_groups.items():
            if not isinstance(group_name, str) or not isinstance(spec, dict):
                continue
            modules = spec.get("modules") or []
            if isinstance(modules, list):
                for module_prefix in modules:
                    if isinstance(module_prefix, str) and module_prefix:
                        prefixes.append((module_prefix, group_name))
            edges = spec.get("may_import") or []
            if isinstance(edges, list):
                may_import[group_name] = frozenset(edge for edge in edges if isinstance(edge, str))
            else:
                may_import[group_name] = frozenset()
        raw_excluded = raw.get("excluded") or []
        excluded = frozenset(item for item in raw_excluded if isinstance(item, str)) if isinstance(raw_excluded, list) else frozenset()
        return cls(prefixes, may_import, excluded)

    @property
    def is_loaded(self) -> bool:
        """Return whether a module-graph policy was loaded."""
        return bool(self._prefix_to_group)

    def group_of(self, module_name: str) -> Optional[str]:
        """Return the group name of ``module_name`` by longest prefix, or ``None`` if excluded/unknown."""
        for prefix in self._excluded:
            if module_name == prefix or module_name.startswith(f"{prefix}."):
                return None
        for prefix, group_name in self._prefix_to_group:
            if module_name == prefix or module_name.startswith(f"{prefix}."):
                return group_name
        return None

    def assess_merge(self, modules: Sequence[str]) -> Tuple[Dict[str, str], str, Tuple[str, ...], Tuple[str, ...]]:
        """Classify whether consolidating functions from ``modules`` obeys the module graph.

        Returns:
            Tuple of ``(groups_by_module, merge_legality, direct_target_groups, shared_lower_groups)``.
        """
        if not self.is_loaded:
            return {}, "unknown", (), ()
        groups_by_module: Dict[str, str] = {}
        unresolved = False
        for module_name in modules:
            group = self.group_of(module_name)
            if group is None:
                unresolved = True
            else:
                groups_by_module[module_name] = group
        if unresolved or not groups_by_module:
            return groups_by_module, "unknown", (), ()
        unique_groups = sorted(set(groups_by_module.values()))
        if len(unique_groups) == 1:
            return groups_by_module, "same_group", (unique_groups[0],), ()

        allowed_sets: Dict[str, FrozenSet[str]] = {
            group: frozenset({group}) | self._may_import.get(group, frozenset())
            for group in unique_groups
        }
        direct_targets = tuple(
            sorted(
                candidate
                for candidate in unique_groups
                if all(candidate in allowed_sets[other] for other in unique_groups)
            )
        )
        if direct_targets:
            return groups_by_module, "direct_import_allowed", direct_targets, ()

        common: Set[str] = set.intersection(*(set(allowed_sets[group]) for group in unique_groups))
        if common:
            return groups_by_module, "shared_lower_group", (), tuple(sorted(common))
        return groups_by_module, "cross_boundary_forbidden", (), ()


class OpenBeadIndex:
    """Lightweight index of open beads in ``.beads/issues.jsonl`` for duplicate-work detection."""

    def __init__(self, beads: Sequence[_OpenBead]) -> None:
        """Store pre-lowercased open bead records."""
        self._beads = tuple(beads)

    @classmethod
    def empty(cls) -> "OpenBeadIndex":
        """Return an empty index when ``.beads/issues.jsonl`` is absent."""
        return cls(())

    @classmethod
    def from_root(cls, root: Path) -> "OpenBeadIndex":
        """Load open (non-closed, non-epic) beads from ``.beads/issues.jsonl`` under ``root``."""
        beads_path = root / ContextDefaults.BEADS_FILE
        if not beads_path.is_file():
            return cls.empty()
        records: List[_OpenBead] = []
        for raw_line in beads_path.read_text(encoding="utf-8").splitlines():
            if not raw_line.strip():
                continue
            try:
                item = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if not isinstance(item, dict):
                continue
            if item.get("status") == "closed" or item.get("issue_type") == "epic":
                continue
            bead_id = item.get("id")
            title = item.get("title")
            description = item.get("description") or ""
            if not isinstance(bead_id, str) or not isinstance(title, str):
                continue
            haystack = f"{title}\n{description if isinstance(description, str) else ''}".lower()
            records.append(_OpenBead(bead_id=bead_id, title=title, haystack_lower=haystack))
        return cls(records)

    def matches_for(self, members: Sequence[FunctionPurpose], limit: int = 5) -> Tuple[Tuple[str, str], ...]:
        """Return up to ``limit`` open beads referencing any member's path or distinctive symbol."""
        if not self._beads:
            return ()
        paths = {member.path.lower() for member in members if member.path}
        symbols = set()
        for member in members:
            for candidate in (member.qualname, member.function_name):
                low = candidate.lower()
                if len(low) >= ContextDefaults.MIN_SYMBOL_MATCH_LENGTH and low not in ContextDefaults.GENERIC_SYMBOLS:
                    symbols.add(low)
        symbol_patterns = [re.compile(rf"\b{re.escape(symbol)}\b") for symbol in sorted(symbols)]

        scored: List[Tuple[int, str, str]] = []
        for bead in self._beads:
            score = 0
            for path in paths:
                if path in bead.haystack_lower:
                    score += 3
            for pattern in symbol_patterns:
                if pattern.search(bead.haystack_lower):
                    score += 2
            if score > 0:
                scored.append((score, bead.bead_id, bead.title))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return tuple((bead_id, title) for _score, bead_id, title in scored[:limit])


def build_architecture_context(
    members: Sequence[FunctionPurpose],
    graph_policy: ModuleGraphPolicy,
    bead_index: OpenBeadIndex,
) -> ArchitectureContext:
    """Build the module-graph and open-bead context for one candidate cluster."""
    modules = [member.module for member in members]
    groups_by_module, legality, direct_targets, shared_lower = graph_policy.assess_merge(modules)
    tracked = bead_index.matches_for(members)
    return ArchitectureContext(
        groups_by_module=groups_by_module,
        merge_legality=legality,
        direct_target_groups=direct_targets,
        shared_lower_groups=shared_lower,
        already_tracked_beads=tracked,
    )
