"""The twin harness reads the cache the session was started with.

The suite's own ``_isolate_cache_environment`` (``tests/conftest.py``) clears every ``HISIM_CACHE_*`` variable before
each test, so that a developer's exported cache never leaks into a run. The twin harness is the exception: a whole
component finds its prepared data by key in the run's cache directories (D19 of
``roadmap/rust_ideas/renovisor_rust_engine_spec.md``), the recorded traces were recorded against the cache volume a
gate mounts, and the gate names that volume in ``HISIM_CACHE_DIRECTORIES``, while the default cache under
``hisim/inputs`` is read-only in a gate's container. This module therefore keeps the value the variable had when pytest
started and sets it again for every test of the harness, after the suite's fixture has cleared it. Unset at start, it
stays unset, and the harness uses the default cache as before.
"""

import os
from typing import Iterator, Optional

import pytest

from hisim.caching import CacheSettings

#: ``HISIM_CACHE_DIRECTORIES`` as pytest found it, read when the harness is collected and before any fixture ran.
CACHE_DIRECTORIES_AT_START: Optional[str] = os.environ.get(CacheSettings.Variables.DIRECTORIES)


@pytest.fixture(autouse=True)
def _cache_directories_of_the_session() -> Iterator[None]:
    """Sets ``HISIM_CACHE_DIRECTORIES`` again to its value at the session's start, if it had one.

    Autouse fixtures of a parent directory's conftest run before this directory's, so this runs after the suite has
    cleared the variable, and a test's own ``monkeypatch.setenv`` still applies after it.
    """
    patcher = pytest.MonkeyPatch()
    if CACHE_DIRECTORIES_AT_START is not None:
        patcher.setenv(CacheSettings.Variables.DIRECTORIES, CACHE_DIRECTORIES_AT_START)
    yield
    patcher.undo()
