"""Rust sizes a configured energy system as Python's sizing kernel does: every field left ``AUTO`` and every lookup.

The oracle (:mod:`tests.rust_references.configured_system`) builds a golden setup's file in Python and records the one
call of the sizing kernel: the configurations it was given, the sources, and the sized configurations and report it
gave back. ``hisim_rust_engine.sized_system(configured_json, sources_json)`` is given the configurations as Rust's
configuring writes them and the sources, and must answer ``{"entries": [{"name", "config"}, ...], "lookups": [...],
"failure": null}``: every configuration after sizing as a record's ``config`` block writes it and the report's
lookups, equal to Python's exactly, or Python's failure as ``"<class>: <message>"``.

The compared setups are those whose classes the heat-pump household holds (the owner's scope, 2026-12-02): the
household itself and every golden setup built from its classes alone. The module is skipped when it lacks the function,
unless ``HISIM_SIZED_REQUIRED`` is set; ``HISIM_SIZED_SETUPS`` narrows the setups.
"""

import functools
import importlib
import json
import os
from typing import Any, List, Set

import pytest
import yaml

from hisim.simulationparameters import SimulationParameters
from tests.rust_references import configured_system
from tests.test_rust_wiring import GOLDEN_SETUPS

pytestmark = pytest.mark.system_setups

REQUIRED_VARIABLE = "HISIM_SIZED_REQUIRED"
SETUPS_VARIABLE = "HISIM_SIZED_SETUPS"
HEAT_PUMP_SETUP = "household_heatpump_building_sizer"
ENGINE_MODULE = "hisim_rust_engine"


@functools.lru_cache(maxsize=None)
def system_of(setup: str) -> configured_system.ConfiguredSystem:
    """The oracle's capture of one file."""
    return configured_system.capture(setup, SimulationParameters.one_week_only(year=2021, seconds_per_timestep=900))


def classes_of(setup: str) -> Set[str]:
    """The component classes an authored file names, as it writes them."""
    with open(f"energy_systems/{setup}.energy_system.yaml", encoding="utf-8") as file:
        document = yaml.safe_load(file)
    return {entry["class"] for entry in document["components"].values()}


def heat_pump_setups() -> List[str]:
    """The golden setups built from the heat-pump household's classes alone, the household first."""
    classes = classes_of(HEAT_PUMP_SETUP)
    covered = [setup for setup in GOLDEN_SETUPS if classes_of(setup) <= classes]
    return [HEAT_PUMP_SETUP] + [setup for setup in covered if setup != HEAT_PUMP_SETUP]


def cases() -> List[str]:
    """The files compared: the ones named, else the heat-pump household's."""
    named = [name for name in os.environ.get(SETUPS_VARIABLE, "").split(",") if name]
    return named or heat_pump_setups()


def port() -> Any:
    """The engine module's ``sized_system``; the case is skipped when it does not exist, unless required."""
    try:
        function = getattr(importlib.import_module(ENGINE_MODULE), "sized_system", None)
    except ImportError:
        function = None
    if function is None:
        if os.environ.get(REQUIRED_VARIABLE):
            pytest.fail(f"{ENGINE_MODULE}.sized_system does not exist")
        pytest.skip(f"{ENGINE_MODULE}.sized_system does not exist")
    return function


@pytest.mark.parametrize("setup", cases())
def test_rust_sizes_the_system_as_python_does(setup: str) -> None:
    """Every sized configuration and every lookup equal Python's, or the same failure."""
    function = port()
    system = system_of(setup)
    got = json.loads(function(configured_system.configured_json(system), json.dumps(system.sources)))
    assert got["failure"] == system.failure, setup
    if system.failure is not None:
        return
    assert [entry["name"] for entry in got["entries"]] == [entry.name for entry in system.entries], setup
    for got_entry, entry in zip(got["entries"], system.entries):
        assert entry.sized is not None
        place = f"{setup}, {entry.name}"
        assert list(got_entry["config"]) == list(entry.sized), f"{place}: the fields or their order differ"
        for field, value in entry.sized.items():
            assert got_entry["config"][field] == value, f"{place}.{field}: {got_entry['config'][field]!r} != {value!r}"
            assert type(got_entry["config"][field]) is type(value), f"{place}.{field}: an int and a float differ"
    expected_lookups = system.report["lookups"]
    assert len(got["lookups"]) == len(expected_lookups), f"{setup}: {len(got['lookups'])} lookups != {len(expected_lookups)}"
    for index, (got_lookup, lookup) in enumerate(zip(got["lookups"], expected_lookups)):
        assert got_lookup == lookup, f"{setup}, lookup {index}: {got_lookup!r} != {lookup!r}"
