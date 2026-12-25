#!/usr/bin/env python3
"""Dump and diff the translator's full output before and after the assembly switch.

RenoVisor's translator starts from recorded twins and is to start from files composed of assemblies instead. This
harness is the one-off proof that both give the same result, not a product interface. It dumps one deterministic
JSON snapshot per translation side and compares two snapshots without translating anything in the compare step:

* every capability probe and every verify base, with the realized configuration of each component
  under the rename map of :data:`~hisim.energy_system.assemblies.twins.COMPOSED_TWINS`,
* the mapping report with component references in targets and subjects renamed by that same table
  and the build-commit stamp stripped, so two checkouts remain comparable,
* the tier-1 verify cell state of every probe,
* the capability document without its ``hisim_targets`` arrays and build stamp.

Diffs are matched against :attr:`SwitchSnapshot.EXPECTED_DIFFERENCES`, an explicit table of path patterns to
their reason. It is empty: dumping and comparing the same side yields no difference at all, and a grouped side
compared with a composed one lists every report target that now names an import parameter, for a person to read.

Examples
--------
    python scripts/renovisor_switch_compare.py dump --out /tmp/twin.json
    python scripts/renovisor_switch_compare.py dump --out /tmp/composed.json
    python scripts/renovisor_switch_compare.py compare /tmp/twin.json /tmp/composed.json
    python scripts/renovisor_switch_compare.py dump --out /tmp/anchor.json --probes anchor

Exit status: ``dump`` returns 0 when it wrote the snapshot; ``compare`` returns 0 when every
difference is listed in :attr:`SwitchSnapshot.EXPECTED_DIFFERENCES` and 1 otherwise.
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import fnmatch
import json
import re
import sys
import traceback
from collections.abc import Mapping, Sequence
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar, Dict, List, Optional, Tuple

from hisim.energy_system.assemblies.twins import COMPOSED_TWINS, rename_port_parts, rename_reference
from hisim.energy_system.emitter import EnergySystemEmitter
from hisim.renovisor.capabilities import CapabilityDocument, Probe, ProbeSet
from hisim.renovisor.economics import RealizedTwin
from hisim.renovisor.request import RequestError
from hisim.renovisor.translate import TranslatedSystem
from hisim.renovisor.verify.leaves import Change, SystemLeaves, diff, edit_sources
from hisim.renovisor.verify.probes import VerificationProbe
from hisim.renovisor.verify.runner import ArtefactCache, Artefacts, Refusal, VerificationRunner


class SwitchSnapshot:
    """What the snapshots are built and compared with."""

    #: Repository root, whose absolute path appears in realized component configs and is replaced in snapshots.
    REPO_ROOT: ClassVar[Path] = Path(__file__).resolve().parent.parent

    #: Diff path patterns expected between the twin side and the composed side, each mapped to why.
    #: ``fnmatch`` syntax applies to a flattened snapshot path, with square brackets matched literally
    #: because the flattened paths spell list selectors as ``fields[path=...]``. It is empty as long as both
    #: sides must agree.
    EXPECTED_DIFFERENCES: ClassVar[Mapping[str, str]] = MappingProxyType({})

    #: Report-target suffixes that name a base file and therefore reduce to its twin stem.
    BASE_FILE_TARGET_SUFFIXES: ClassVar[Tuple[str, ...]] = (
        ".grouped.energy_system.yaml",
        ".composed.energy_system.yaml",
    )

    #: Snapshot format version, raised if the snapshot's shape changes incompatibly.
    VERSION: ClassVar[int] = 1

    #: Keys that distinguish a list of mappings in a snapshot, in order of preference.
    LIST_KEYS: ClassVar[Tuple[str, ...]] = ("path", "field", "id", "measure_id", "name", "key")


def twin_stem_of(base_file_name: str) -> str:
    """Return the ``COMPOSED_TWINS`` stem of a grouped or composed base file name.

    Args:
        base_file_name: A base file name such as ``household_gas_building_sizer.grouped.energy_system.yaml``.

    Returns:
        The stem, e.g. ``household_gas_building_sizer``.

    Raises:
        KeyError: If the stem is not a row of :data:`COMPOSED_TWINS`, which must fail loudly rather
            than hide a missing rename map.
    """
    name = Path(base_file_name).name
    suffix = ".energy_system.yaml"
    if name.endswith(suffix):
        name = name[: -len(suffix)]
    for variant in (".grouped", ".composed"):
        if name.endswith(variant):
            name = name[: -len(variant)]
            break
    if name not in COMPOSED_TWINS:
        raise KeyError(f"{base_file_name!r} has no row in COMPOSED_TWINS (stem {name!r})")
    return name


def rename_map_for(base_file_name: str) -> Mapping[str, str]:
    """Return the composed-to-twin rename map for one base file name."""
    return COMPOSED_TWINS[twin_stem_of(base_file_name)].rename


def rename_target(target: str, mapping: Mapping[str, str]) -> str:
    """Return a mapping-report target with a leading component reference renamed, or unchanged."""
    if target in mapping:
        return mapping[target]
    component, dot, rest = target.partition(".")
    if dot and component in mapping:
        return f"{mapping[component]}.{rest}"
    return target


def _normalize_report_target(target: str, base_file: Optional[str]) -> str:
    """Return a report target equal to a base file reduced to its twin stem, or unchanged."""
    if base_file and target == base_file:
        return twin_stem_of(target)
    if target.endswith(SwitchSnapshot.BASE_FILE_TARGET_SUFFIXES):
        return twin_stem_of(target)
    return target


def _rename_note(note: str, mapping: Mapping[str, str]) -> str:
    """Return report prose with component references and port-name parts renamed by *mapping*."""
    for component in sorted(mapping, key=lambda name: (-len(name), name)):
        pattern = re.compile(rf"(?<![\w-]){re.escape(component)}(?![\w-])")
        note = pattern.sub(mapping[component], note)
    return rename_port_parts(note, mapping)


def rename_report(report: Mapping[str, Any], mapping: Mapping[str, str]) -> Dict[str, Any]:
    """Return a comparable copy of one mapping report, its targets and subjects renamed by *mapping*.

    The build-commit fields and translator version are dropped because they differ between two
    checkouts even when every probe translates identically; the base file and any base-file target
    are reduced to their twin stem, and component references in targets and notes are renamed, so a
    grouped and a composed base of one family compare equal. Subject collections are sorted after
    renaming, because addresses and twin names order differently.
    """
    result = copy.deepcopy(dict(report))
    raw_base_file = result.get("base_file")
    base_file = raw_base_file if isinstance(raw_base_file, str) and raw_base_file else None
    if base_file is not None:
        result["base_file"] = twin_stem_of(base_file)
    translator = result.get("translator")
    if isinstance(translator, dict):
        for key in ("version", "commit", "hisim_commit"):
            translator.pop(key, None)
    for row in result.get("fields", []):
        if not isinstance(row, dict):
            continue
        if isinstance(row.get("target"), str):
            target = _normalize_report_target(row["target"], base_file)
            row["target"] = rename_target(target, mapping)
        if isinstance(row.get("note"), str):
            row["note"] = _rename_note(row["note"], mapping)
    if isinstance(result.get("writes"), list):
        for row in result["writes"]:
            if not isinstance(row, dict):
                continue
            if isinstance(row.get("field"), str):
                row["field"] = rename_target(row["field"], mapping)
            if isinstance(row.get("rule"), str):
                row["rule"] = _rename_note(row["rule"], mapping)
        result["writes"] = sorted(
            result["writes"],
            key=lambda row: str(row.get("field", "")) if isinstance(row, dict) else "",
        )
    for row in result.get("measures", []):
        if not isinstance(row, dict):
            continue
        if isinstance(row.get("targets"), list):
            row["targets"] = sorted(
                rename_reference(_normalize_report_target(target, base_file), mapping)
                for target in row["targets"]
            )
        if isinstance(row.get("note"), str):
            row["note"] = _rename_note(row["note"], mapping)
        for option in row.get("options", []):
            if isinstance(option, dict) and isinstance(option.get("note"), str):
                option["note"] = _rename_note(option["note"], mapping)
    if isinstance(result.get("subjects"), dict):
        result["subjects"] = {
            rename_reference(subject, mapping): value
            for subject, value in sorted(result["subjects"].items(), key=lambda item: rename_reference(item[0], mapping))
        }
    for key in ("unpriced_subjects", "costless_subjects"):
        if isinstance(result.get(key), list):
            result[key] = sorted(rename_reference(subject, mapping) for subject in result[key])
    if isinstance(result.get("subject_notes"), dict):
        result["subject_notes"] = {
            rename_reference(subject, mapping): _rename_note(note, mapping)
            for subject, note in sorted(result["subject_notes"].items(), key=lambda item: rename_reference(item[0], mapping))
        }
    if isinstance(result.get("replaces_subjects"), dict):
        result["replaces_subjects"] = {
            rename_reference(subject, mapping): sorted(rename_reference(name, mapping) for name in names)
            for subject, names in sorted(
                result["replaces_subjects"].items(), key=lambda item: rename_reference(item[0], mapping)
            )
        }
    return result


def _rename_text(value: str, mapping: Mapping[str, str]) -> str:
    """Return one realized config string with component references and port-name parts renamed."""
    return rename_port_parts(rename_reference(value, mapping), mapping)


def _jsonable(value: Any, mapping: Mapping[str, str]) -> Any:
    """Return a realized configuration value as deterministic JSON, renamed and repo-path independent."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        result: Any = {
            _rename_text(str(item.name), mapping): _jsonable(getattr(value, item.name), mapping)
            for item in dataclasses.fields(value)
        }
    elif isinstance(value, Enum):
        result = _jsonable(value.value if isinstance(value.value, (str, int, float, bool)) else value.name, mapping)
    elif isinstance(value, str):
        result = _rename_text(value, mapping).replace(str(SwitchSnapshot.REPO_ROOT), "<repo>")
    elif isinstance(value, Mapping):
        result = {
            _rename_text(str(key), mapping): _jsonable(child, mapping)
            for key, child in value.items()
        }
    elif isinstance(value, (list, tuple)):
        result = [_jsonable(child, mapping) for child in value]
    elif value is None or isinstance(value, (int, float, bool)):
        result = value
    else:
        result = _rename_text(str(value), mapping).replace(str(SwitchSnapshot.REPO_ROOT), "<repo>")
    return result


def components_snapshot(model: Any, mapping: Mapping[str, str]) -> Dict[str, Any]:
    """Return every realized component's class and configuration keyed by its renamed twin name.

    Raises:
        ValueError: If two addresses rename to the same twin name, which would silently drop one.
    """
    components: Dict[str, Any] = {}
    for name, class_name, config in RealizedTwin.of(model).components:
        renamed = rename_reference(name, mapping)
        if renamed in components:
            raise ValueError(f"two components rename to {renamed!r}")
        components[renamed] = {"class": class_name, "config": _jsonable(config, mapping)}
    return components


def without_hisim_targets(value: Any) -> Any:
    """Return a deep copy of a capability document with every ``hisim_targets`` key removed."""
    if isinstance(value, Mapping):
        return {
            key: without_hisim_targets(child)
            for key, child in value.items()
            if key != "hisim_targets"
        }
    if isinstance(value, list):
        return [without_hisim_targets(child) for child in value]
    return copy.deepcopy(value)


def comparable_capability(body: Mapping[str, Any]) -> Dict[str, Any]:
    """Return the capability document without ``hisim_targets`` or build-specific stamps."""
    result: Dict[str, Any] = dict(without_hisim_targets(body))
    result.pop("engine_version", None)
    translator = result.get("translator")
    if isinstance(translator, dict):
        for key in ("version", "commit", "hisim_commit"):
            translator.pop(key, None)
    return result


class SnapshotCache(ArtefactCache):
    """An artefact cache that also retains each translated system for the component snapshot.

    Mirrors ``ArtefactCache._translate`` (which discards the translated model after flattening it)
    so one verification pass both computes the cell states and supplies the realized components.
    """

    def __init__(self, base_files_directory: Optional[Path] = None) -> None:
        """Create an empty cache retaining translated systems by request hash."""
        super().__init__(base_files_directory)
        self.translated: Dict[str, TranslatedSystem] = {}

    def _translate(self, key: str, document: Mapping[str, Any]) -> Artefacts:  # noqa: SLF001
        """Translate one request, retaining the translated system when it finishes."""
        try:
            translated = self._runner.translate(document)
            self.translated[key] = translated
            rendered = EnergySystemEmitter.to_document(translated.model)
        except RequestError as error:
            return Artefacts(request_hash=key, refusal=Refusal(problems=error.problems, structural=error.structural))
        except Exception as error:  # pylint: disable=broad-except  # every failure is reported by name
            return Artefacts(
                request_hash=key, error=f"{type(error).__name__}: {error}", traceback=traceback.format_exc()
            )
        return Artefacts(
            request_hash=key,
            report=translated.report.to_json(),
            system=SystemLeaves.of(rendered, translated.economic_context, translated.base_file_name),
            sources=edit_sources(translated.edits),
            hits=self._runner.whitelist.hits(),
        )


def _artifact_snapshot(
    key: str,
    artefact: Artefacts,
    cache: SnapshotCache,
    cells: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Return one probe or base's deterministic snapshot from its cached artefacts."""
    row: Dict[str, Any] = {"request_hash": key}
    if artefact.refusal is not None:
        row["outcome"] = "refused"
        row["refusal"] = artefact.refusal.to_json()
    elif artefact.error is not None:
        row["outcome"] = "error"
        row["error"] = artefact.error
    else:
        translated = cache.translated.get(key)
        if translated is None or artefact.report is None:
            raise RuntimeError(f"the finished translation {key} was not retained by the snapshot cache")
        mapping = rename_map_for(translated.base_file_name)
        row["outcome"] = "translated"
        row["base_file"] = twin_stem_of(translated.base_file_name)
        row["components"] = components_snapshot(translated.model, mapping)
        row["mapping_report"] = rename_report(artefact.report, mapping)
    if cells is not None:
        row["cells"] = cells
    return row


def _base_key(probe: VerificationProbe) -> Optional[str]:
    """Return a stable key for a probe's verify base, or ``None`` for the anchor."""
    if probe.base_document is None or probe.base_request_hash is None:
        return None
    if probe.base_name and not probe.base_name.startswith("("):
        return probe.base_name
    return f"base:{probe.base_request_hash}"


def capture_snapshot(
    probes: Optional[Sequence[Probe]] = None,
    base_files_directory: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run tier 1 over *probes* and return the complete deterministic snapshot.

    Args:
        probes: Probes to translate; the whole capability set when omitted.
        base_files_directory: Where the recorded twins live; ``energy_systems/`` when omitted.

    Returns:
        The snapshot with ``probes``, ``bases`` and the ``capability`` document; a probe subset is
        aggregated with :meth:`CapabilityDocument.assemble`, since full-run announcements only hold
        for the whole probe set.
    """
    cache = SnapshotCache(base_files_directory)
    runner = VerificationRunner(base_files_directory, cache=cache)
    report = runner.run(probes)
    probe_rows: Dict[str, Any] = {}
    base_rows: Dict[str, Any] = {}
    base_hashes: Dict[str, Optional[str]] = {}
    for verdict in report.verdicts:
        probe = verdict.probe
        probe_cells = {stage.value: state.value for stage, state in verdict.cells.items()}
        probe_rows[probe.name] = _artifact_snapshot(
            verdict.tested.request_hash, verdict.tested, cache, cells=probe_cells
        )
        base_key = _base_key(probe)
        if base_key is None or verdict.base is None:
            continue
        expected_hash = probe.base_request_hash
        if base_key in base_hashes and base_hashes[base_key] != expected_hash:
            base_key = f"{base_key}:{expected_hash}"
        base_hashes[base_key] = expected_hash
        base_rows[base_key] = _artifact_snapshot(verdict.base.request_hash, verdict.base, cache)
    if probes is None:
        capability = CapabilityDocument.from_results(runner.results, runner.whitelist)
    else:
        capability = CapabilityDocument.assemble(runner.results, runner.whitelist)
    return {
        "version": SwitchSnapshot.VERSION,
        "probes": probe_rows,
        "bases": base_rows,
        "capability": comparable_capability(capability.body),
    }


def flatten_snapshot(value: Any, prefix: str = "", into: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return a snapshot as a flat ``path -> value`` table for deterministic comparison.

    A list of mappings that all carry one distinguishing key in :attr:`SwitchSnapshot.LIST_KEYS` is keyed by that
    key, so inserting an element never renumbers every later element; any other list is one leaf.
    """
    table = {} if into is None else into
    if isinstance(value, Mapping):
        if not value:
            table[prefix] = {}
        for key, child in value.items():
            flatten_snapshot(child, f"{prefix}.{key}" if prefix else str(key), table)
        return table
    if isinstance(value, list):
        if not value:
            table[prefix] = []
            return table
        if all(isinstance(item, Mapping) for item in value):
            for candidate in SwitchSnapshot.LIST_KEYS:
                values = [item.get(candidate) for item in value]
                if all(item is not None for item in values) and len({str(item) for item in values}) == len(values):
                    for item in value:
                        key = item[candidate]
                        child = {name: content for name, content in item.items() if name != candidate}
                        flatten_snapshot(child, f"{prefix}[{candidate}={key}]", table)
                    return table
        table[prefix] = value
        return table
    table[prefix] = value
    return table


def diff_snapshots(before: Mapping[str, Any], after: Mapping[str, Any]) -> Tuple[Change, ...]:
    """Return every leaf that differs between two snapshots, sorted by path."""
    return diff(flatten_snapshot(before), flatten_snapshot(after))


def expected_reason(path: str, expected: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Return the reason why *path* is expected to differ, or ``None`` when it is unexpected."""
    table = SwitchSnapshot.EXPECTED_DIFFERENCES if expected is None else expected
    for pattern in sorted(table):
        literal = pattern.replace("[", "[[]")
        if fnmatch.fnmatchcase(path, literal):
            return table[pattern]
    return None


def split_differences(
    changes: Sequence[Change], expected: Optional[Mapping[str, str]] = None
) -> Tuple[Tuple[Change, ...], Tuple[Change, ...]]:
    """Return ``(expected, unexpected)`` differences for one change list."""
    expected_changes: List[Change] = []
    unexpected: List[Change] = []
    for change in changes:
        if expected_reason(change.path, expected) is None:
            unexpected.append(change)
        else:
            expected_changes.append(change)
    return tuple(expected_changes), tuple(unexpected)


def compare_snapshots(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    expected: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Compare two snapshots and return the machine-readable diff report."""
    table = SwitchSnapshot.EXPECTED_DIFFERENCES if expected is None else expected
    changes = diff_snapshots(before, after)
    expected_changes, unexpected = split_differences(changes, table)
    rows: List[Dict[str, Any]] = []
    expected_paths = {change.path for change in expected_changes}
    for change in changes:
        row = change.to_json()
        if change.path in expected_paths:
            row["expected"] = expected_reason(change.path, table)
        rows.append(row)
    return {
        "differences": rows,
        "expected": [change.to_json() for change in expected_changes],
        "unexpected": [change.to_json() for change in unexpected],
    }


def _select_probes(names: Optional[Sequence[str]]) -> Optional[Sequence[Probe]]:
    """Return the named capability probes, or ``None`` for the whole set."""
    if not names:
        return None
    available = {probe.name: probe for probe in ProbeSet.build()}
    unknown = [name for name in names if name not in available]
    if unknown:
        raise ValueError(f"unknown probe(s): {', '.join(unknown)}")
    return [available[name] for name in names]


def _write_json(path: Path, value: Any) -> None:
    """Write deterministic JSON to *path*, creating its parent directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


class SwitchCompareCli:
    """The ``dump`` and ``compare`` subcommands."""

    @classmethod
    def parser(cls) -> argparse.ArgumentParser:
        """Return the command-line parser."""
        parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
        subparsers = parser.add_subparsers(dest="command", required=True)
        dump = subparsers.add_parser("dump", help="translate the probes and write one snapshot JSON")
        dump.add_argument("--out", required=True, metavar="FILE", help="where to write the snapshot JSON")
        dump.add_argument(
            "--base-files",
            default=None,
            help="directory holding the recorded energy-system files (default: energy_systems/)",
        )
        dump.add_argument(
            "--probes",
            nargs="+",
            default=None,
            metavar="NAME",
            help="optional capability probe names to dump instead of the whole set",
        )
        compare = subparsers.add_parser("compare", help="diff two snapshot JSON files without translating")
        compare.add_argument("before", metavar="BEFORE", help="the earlier snapshot JSON")
        compare.add_argument("after", metavar="AFTER", help="the later snapshot JSON")
        compare.add_argument("--out", default=None, metavar="FILE", help="optional file for the diff JSON")
        return parser

    @classmethod
    def main(cls, argv: Optional[Sequence[str]] = None) -> int:
        """Run the chosen subcommand and return its exit code."""
        arguments = cls.parser().parse_args(argv)
        if arguments.command == "dump":
            snapshot = capture_snapshot(
                _select_probes(arguments.probes),
                Path(arguments.base_files) if arguments.base_files else None,
            )
            _write_json(Path(arguments.out), snapshot)
            print(
                f"dumped {len(snapshot['probes'])} probe(s), {len(snapshot['bases'])} base(s) "
                f"to {arguments.out}"
            )
            return 0
        before = json.loads(Path(arguments.before).read_text(encoding="utf-8"))
        after = json.loads(Path(arguments.after).read_text(encoding="utf-8"))
        report = compare_snapshots(before, after)
        if arguments.out:
            _write_json(Path(arguments.out), report)
        print(
            f"{len(report['differences'])} difference(s): {len(report['expected'])} expected, "
            f"{len(report['unexpected'])} unexpected"
        )
        for row in report["unexpected"]:
            print(f"UNEXPECTED {row['path']}")
        return 1 if report["unexpected"] else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the comparison harness command line."""
    return SwitchCompareCli.main(argv)


if __name__ == "__main__":
    sys.exit(main())
