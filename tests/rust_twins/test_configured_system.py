"""Rust configures an authored energy-system file as Python does: every entry's configuration before sizing.

The oracle (:mod:`tests.rust_references.configured_system`) builds every golden setup's authored file in Python and
records the configurations the sizing kernel was given. ``hisim_rust_wiring.configured_system(file_text)`` reads the
same file and must answer, in the same order, every entry's name, configuration class and configuration as a record's
``config`` block writes it (``AUTO`` for a field left to size, an inline law as its tree), equal to Python's exactly.

The module is skipped when it lacks the function, unless ``HISIM_CONFIGURED_REQUIRED`` is set;
``HISIM_CONFIGURED_SETUPS`` narrows the setups.
"""

import functools
import importlib
import json
import os
from typing import Any, List

import pytest

from hisim.simulationparameters import SimulationParameters
from tests.rust_references import configured_system
from tests.test_rust_wiring import GOLDEN_SETUPS

pytestmark = pytest.mark.system_setups

REQUIRED_VARIABLE = "HISIM_CONFIGURED_REQUIRED"
SETUPS_VARIABLE = "HISIM_CONFIGURED_SETUPS"
MODULE = "hisim_rust_wiring"


def cases() -> List[str]:
    """The files compared: every golden setup's, or the ones named."""
    named = [name for name in os.environ.get(SETUPS_VARIABLE, "").split(",") if name]
    return named or GOLDEN_SETUPS


@functools.lru_cache(maxsize=None)
def system_of(setup: str) -> configured_system.ConfiguredSystem:
    """The oracle's capture of one file."""
    return configured_system.capture(setup, SimulationParameters.one_week_only(year=2021, seconds_per_timestep=900))


def port() -> Any:
    """The module's ``configured_system``; the case is skipped when it does not exist, unless required."""
    try:
        function = getattr(importlib.import_module(MODULE), "configured_system", None)
    except ImportError:
        function = None
    if function is None:
        if os.environ.get(REQUIRED_VARIABLE):
            pytest.fail(f"{MODULE}.configured_system does not exist")
        pytest.skip(f"{MODULE}.configured_system does not exist")
    return function


@pytest.mark.parametrize("setup", cases())
def test_rust_configures_the_file_as_python_does(setup: str) -> None:
    """Every entry's name, class and configuration before sizing equal Python's, in Python's order."""
    function = port()
    system = system_of(setup)
    got = json.loads(function(system.file_text))
    expected = json.loads(configured_system.configured_json(system))
    assert [entry["name"] for entry in got] == [entry["name"] for entry in expected], setup
    for got_entry, expected_entry in zip(got, expected):
        place = f"{setup}, {expected_entry['name']}"
        assert got_entry["config_class"] == expected_entry["config_class"], place
        assert list(got_entry["config"]) == list(expected_entry["config"]), f"{place}: the fields or their order differ"
        for field, value in expected_entry["config"].items():
            assert got_entry["config"][field] == value, f"{place}.{field}: {got_entry['config'][field]!r} != {value!r}"
            assert type(got_entry["config"][field]) is type(value), f"{place}.{field}: an int and a float differ"
