"""A pytest plugin that records every energy-system document a test session reads from text (bead 4fhq.36.1).

The tests of groups and variants (``tests/test_energy_system_groups.py``, ``tests/test_energy_system_variants.py``)
write the small documents that break or expand one switch each, inline. The Rust reader must refuse and expand those
documents as Python does, so :mod:`tests.rust_references.expanded_system` runs the two modules once with this plugin and
takes every document they read as a case: every text :meth:`hisim.energy_system.document.RawDocument.read` is given,
and every model :class:`hisim.energy_system.groups.GroupExpander` is built for, dumped.

Load it with ``-p tests.rust_references.document_capture`` and name the JSON file the documents go to in
``HISIM_CAPTURED_DOCUMENTS``; nothing is recorded without it. Example::

    HISIM_CAPTURED_DOCUMENTS=/tmp/documents.json python -m pytest -p tests.rust_references.document_capture \\
        tests/test_energy_system_groups.py
"""

import json
import os
from typing import Any, List

from hisim.energy_system import groups
from hisim.energy_system.document import RawDocument
from hisim.energy_system.loader import dump_energy_system

TARGET_VARIABLE = "HISIM_CAPTURED_DOCUMENTS"

#: The documents read so far, in the order the session read them, each once.
CAPTURED: List[str] = []


def remember(text: str) -> None:
    """Keep a document once, in the order it was first read."""
    if text not in CAPTURED:
        CAPTURED.append(text)


def pytest_configure(config: Any) -> None:  # pylint: disable=unused-argument  # a pytest hook's signature
    """Wrap the two entry points every document passes through, when a target file is named."""
    if not os.environ.get(TARGET_VARIABLE):
        return
    read = RawDocument.read
    expander_init = groups.GroupExpander.__init__

    def recording_read(cls: Any, source: Any) -> Any:  # pylint: disable=unused-argument  # a classmethod's signature
        if isinstance(source, str) and "\n" in source:
            remember(source)
        return read(source)

    def recording_init(self: Any, model: Any) -> None:
        try:
            remember(dump_energy_system(model))
        except Exception:  # pylint: disable=broad-exception-caught  # a model a test built half-valid is not a case
            pass
        expander_init(self, model)

    RawDocument.read = classmethod(recording_read)  # type: ignore[method-assign, assignment]
    groups.GroupExpander.__init__ = recording_init  # type: ignore[method-assign]


def pytest_unconfigure(config: Any) -> None:  # pylint: disable=unused-argument  # a pytest hook's signature
    """Write the documents read to the target file."""
    target = os.environ.get(TARGET_VARIABLE)
    if target:
        with open(target, "w", encoding="utf-8") as file:
            json.dump(CAPTURED, file)
