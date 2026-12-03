"""Rust reads an authored energy-system document and applies its groups and variants as Python does (bead 4fhq.36.1).

``hisim_rust_engine.expanded_energy_system(file_text)`` reads the document as Python's
:func:`hisim.energy_system.loader.parse_energy_system` reads text and expands it as
:func:`hisim.energy_system.groups.expand_groups` does. It must answer ``{"text", "record", "failure"}``: the expanded file
in the format's one written style (:func:`hisim.energy_system.loader.dump_energy_system`) and the expansion record's
lines (:meth:`hisim.energy_system.groups.ExpansionRecord.describe`), equal to Python's exactly; or, for a document Python
refuses, ``text`` and ``record`` null and ``failure`` Python's refusal as ``"<class>: <message>"``.

One case per shipped authored file of schema version 3 and format mockup, comparing the file and every switch of it (a
group flipped, all groups off, another option of a variant selected), and one case comparing every document the group,
variant and loader tests read (:mod:`tests.rust_references.expanded_system`). The module is skipped when the engine
lacks the function, unless ``HISIM_EXPANDED_REQUIRED`` is set.
"""

import importlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest

from tests.rust_references import expanded_system

pytestmark = pytest.mark.base

ENGINE_MODULE = "hisim_rust_engine"
REQUIRED_VARIABLE = "HISIM_EXPANDED_REQUIRED"
SHIPPED = expanded_system.shipped_paths()


def rust_expansion() -> Any:
    """The engine's function; the case is skipped when it does not exist, unless required."""
    try:
        function = getattr(importlib.import_module(ENGINE_MODULE), "expanded_energy_system", None)
    except ImportError:
        function = None
    if function is None:
        if os.environ.get(REQUIRED_VARIABLE):
            pytest.fail(f"{ENGINE_MODULE}.expanded_energy_system does not exist")
        pytest.skip(f"{ENGINE_MODULE}.expanded_energy_system does not exist")
    return function


def difference(label: str, text: str, function: Any) -> Optional[str]:
    """Where Rust's answer for one document parts from Python's, or ``None`` when they are equal."""
    expected = expanded_system.python_expansion(text)
    got: Dict[str, Any] = json.loads(function(text))
    if got["failure"] != expected["failure"]:
        return f"{label}: the refusal differs: {got['failure']!r} != {expected['failure']!r}"
    if got["record"] != expected["record"]:
        return f"{label}: the expansion record differs: {got['record']!r} != {expected['record']!r}"
    if got["text"] == expected["text"]:
        return None
    got_lines, expected_lines = (got["text"] or "").splitlines(), (expected["text"] or "").splitlines()
    first = next((index for index, (one, other) in enumerate(zip(got_lines, expected_lines)) if one != other), None)
    if first is None:
        return f"{label}: the expanded file differs, {len(got_lines)} lines != {len(expected_lines)} lines"
    return f"{label}: the expanded file differs, line {first + 1}: {got_lines[first]!r} != {expected_lines[first]!r}"


def assert_all_equal(cases: Sequence[Tuple[str, str]]) -> None:
    """Every document of the cases expands, or is refused, as Python does."""
    function = rust_expansion()
    found: List[str] = [problem for label, text in cases if (problem := difference(label, text, function)) is not None]
    assert not found, f"{len(found)} of {len(cases)} documents differ:\n" + "\n".join(found)


@pytest.mark.parametrize("path", SHIPPED, ids=[Path(path).name for path in SHIPPED])
def test_rust_expands_a_shipped_file_and_every_switch_of_it_as_python_does(path: str) -> None:
    """The file as shipped and every switch of it expand, or are refused, as Python does."""
    cases = expanded_system.file_cases(path)
    assert cases, f"{path} is not a document the expansion covers: Python refuses it with an error outside the format's own"
    assert_all_equal(cases)


def test_rust_expands_every_document_the_group_and_variant_tests_read_as_python_does() -> None:
    """Every document the group, variant and loader tests read expands, or is refused, as Python does."""
    rust_expansion()
    assert_all_equal(expanded_system.test_documents())
