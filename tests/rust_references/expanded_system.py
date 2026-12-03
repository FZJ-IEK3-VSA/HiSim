"""What Python's reader and group expansion make of an authored energy-system document (bead 4fhq.36.1).

A run reads the authored file (:func:`hisim.energy_system.loader.parse_energy_system`) and applies its two switches
(:func:`hisim.energy_system.groups.expand_groups`): the members of a disabled group and of every variant option not
selected are removed, with every input item and sizing source that named them. :func:`python_expansion` is that step's
answer for one document: the expanded file in the format's one written style (:func:`dump_energy_system`) and the
expansion record's lines (:meth:`ExpansionRecord.describe`), or the refusal as ``"<class>: <message>"``.

The corpus a Rust expansion is compared on, each document given as text:

- every shipped authored file of schema version 3 (:func:`shipped_paths`; the ``.composed`` twins import assemblies,
  bead 4fhq.36.7) and the three format mockups (``roadmap/declarative_energy_systems/``);
- every switch of each (:func:`file_cases`): every group flipped on its own, all groups off, every option of every
  variant selected;
- every document the group, variant and loader tests read (:func:`test_documents`, through
  :mod:`tests.rust_references.document_capture`).

Only documents in scope are kept (:func:`in_scope`): a YAML mapping of schema version 3 without ``imports`` or
``metadata`` that Python either expands or refuses with one of its energy-system errors. Building the corpus parses
files and runs the tests' modules once, so nothing here runs when a test module is collected.
"""

import functools
import glob
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

import yaml

from hisim.energy_system.errors import EnergySystemError
from hisim.energy_system.groups import expand_groups
from hisim.energy_system.loader import dump_energy_system, parse_energy_system
from hisim.energy_system.model import EnergySystemFile
from tests.rust_references import document_capture

MOCKUPS = sorted(glob.glob("roadmap/declarative_energy_systems/energy_system_mockup*.yaml"))
CAPTURED_MODULES = (
    "tests/test_energy_system_groups.py",
    "tests/test_energy_system_variants.py",
    "tests/test_energy_system_loader.py",
)


def python_expansion(text: str) -> Dict[str, Any]:
    """The expanded file and the expansion record Python gives for a document read from text, or its refusal."""
    try:
        expanded, record = expand_groups(parse_energy_system(text))
    except EnergySystemError as error:
        return {"text": None, "record": None, "failure": f"{type(error).__name__}: {error}"}
    return {"text": dump_energy_system(expanded), "record": list(record.describe()), "failure": None}


def in_scope(text: str) -> bool:
    """Whether a document is one the groups-and-variants expansion covers: a YAML mapping of schema version 3 without
    imports or a run's metadata, which Python expands or refuses with an energy-system error."""
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError:
        return False
    if not isinstance(document, dict) or document.get("schema_version") != 3:
        return False
    if "imports" in document or "metadata" in document:
        return False
    try:
        python_expansion(text)
    except Exception:  # pylint: disable=broad-exception-caught  # an error outside the format's own is not compared
        return False
    return True


def switched(text: str) -> List[Tuple[str, str]]:
    """Every switch of a document on its own, written in the format's style: each group flipped, all groups off, each
    option of each variant selected (the one already selected left out)."""
    model: EnergySystemFile = parse_energy_system(text)
    found: List[Tuple[str, str]] = []
    for name, group in model.groups.items():
        flipped = {**model.groups, name: group.model_copy(update={"enabled": not group.enabled})}
        found.append((f"group {name} {'off' if group.enabled else 'on'}", dump_energy_system(model.model_copy(update={"groups": flipped}))))
    if len(model.groups) > 1:
        off = {name: group.model_copy(update={"enabled": False}) for name, group in model.groups.items()}
        found.append(("all groups off", dump_energy_system(model.model_copy(update={"groups": off}))))
    for name, variant in model.variants.items():
        for option in variant.options:
            if option != variant.selected:
                chosen = {**model.variants, name: variant.model_copy(update={"selected": option})}
                found.append((f"variant {name}={option}", dump_energy_system(model.model_copy(update={"variants": chosen}))))
    return found


def shipped_paths() -> List[str]:
    """The shipped authored files of schema version 3 and the mockups: the files a case is named after."""
    return [path for path in sorted(glob.glob("energy_systems/*.energy_system.yaml")) if ".composed." not in path] + MOCKUPS


@functools.lru_cache(maxsize=None)
def file_cases(path: str) -> Tuple[Tuple[str, str], ...]:
    """One shipped file and every switch of it, as ``(label, text)``; nothing for a file out of scope."""
    text = Path(path).read_text(encoding="utf-8")
    if not in_scope(text):
        return ()
    return (("as shipped", text),) + tuple((label, other) for label, other in switched(text) if in_scope(other))


def captured() -> List[str]:
    """Every document the group, variant and loader tests read, in the order they read them."""
    with tempfile.TemporaryDirectory(prefix="captured_documents_") as directory:
        target = os.path.join(directory, "documents.json")
        environment = {**os.environ, document_capture.TARGET_VARIABLE: target}
        command = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "no:xdist", "-q"]
        subprocess.run([*command, "-p", document_capture.__name__, *CAPTURED_MODULES], env=environment, check=False, capture_output=True)
        if not os.path.exists(target):
            raise RuntimeError(f"the capture of {', '.join(CAPTURED_MODULES)} wrote no documents")
        with open(target, encoding="utf-8") as file:
            documents: List[str] = json.load(file)
    return documents


@functools.lru_cache(maxsize=None)
def test_documents() -> Tuple[Tuple[str, str], ...]:
    """The documents the group, variant and loader tests read that no shipped file or switch already is."""
    seen = {text for path in shipped_paths() for _, text in file_cases(path)}
    found: List[Tuple[str, str]] = []
    for text in captured():
        if text not in seen and in_scope(text):
            seen.add(text)
            found.append((f"test document {len(found) + 1:03d}", text))
    return tuple(found)
