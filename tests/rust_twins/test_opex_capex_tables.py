"""Rust's opex and capex tables are Python's: the same rows and the same CSV text from the same component costs.

The oracle (:mod:`tests.rust_references.opex_capex_tables`) records, for the first week of every golden setup at
900 s and the heat-pump household's full year, the inputs ``opex_calculation`` and ``capex_calculation`` read and the
rows and files they give. ``hisim_rust_engine.opex_calculation`` and ``capex_calculation`` are given those inputs as
JSON and must answer ``(rows_json, csv_text)`` equal to Python's: every cell bit for bit, the CSV byte for byte.

The engine module is skipped when it lacks the two functions, unless ``HISIM_TABLES_REQUIRED`` is set;
``HISIM_TABLES_SETUPS`` narrows the setups.
"""

import functools
import importlib
import json
import os
from typing import Any, List, Tuple

import pytest

from hisim.simulationparameters import SimulationParameters
from tests.rust_references import opex_capex_tables
from tests.test_rust_wiring import GOLDEN_SETUPS

pytestmark = pytest.mark.system_setups

REQUIRED_VARIABLE = "HISIM_TABLES_REQUIRED"
SETUPS_VARIABLE = "HISIM_TABLES_SETUPS"
FULL_YEAR_SETUP = "household_heatpump_building_sizer"
ENGINE_MODULE = "hisim_rust_engine"


def cases() -> List[Tuple[str, str]]:
    """The runs compared: every golden setup's first week, and the heat-pump household's year."""
    named = [name for name in os.environ.get(SETUPS_VARIABLE, "").split(",") if name]
    setups = named or GOLDEN_SETUPS
    runs = [(setup, "one_week") for setup in setups]
    if FULL_YEAR_SETUP in setups:
        runs.append((FULL_YEAR_SETUP, "full_year"))
    return runs


@functools.lru_cache(maxsize=None)
def tables_of(setup: str, window: str) -> opex_capex_tables.RunTables:
    """The oracle's capture of one run."""
    parameters = (SimulationParameters.full_year if window == "full_year" else SimulationParameters.one_week_only)(
        year=2021, seconds_per_timestep=900
    )
    return opex_capex_tables.capture(setup, parameters)


def port(name: str) -> Any:
    """The engine module's function ``name``; the case is skipped when it does not exist, unless required."""
    try:
        function = getattr(importlib.import_module(ENGINE_MODULE), name, None)
    except ImportError:
        function = None
    if function is None:
        if os.environ.get(REQUIRED_VARIABLE):
            pytest.fail(f"{ENGINE_MODULE}.{name} does not exist")
        pytest.skip(f"{ENGINE_MODULE}.{name} does not exist")
    return function


@pytest.mark.parametrize("table", ["opex", "capex"])
@pytest.mark.parametrize("setup,window", cases())
def test_the_rust_table_is_python_s(setup: str, window: str, table: str) -> None:
    """The rows and the CSV text of one table of one run equal Python's."""
    function = port(f"{table}_calculation")
    reference: opex_capex_tables.TableReference = getattr(tables_of(setup, window), table)
    rows_json, csv = function(opex_capex_tables.inputs_json(reference))
    rows = json.loads(rows_json)
    assert len(rows) == len(reference.rows), f"{len(rows)} rows != {len(reference.rows)}: {rows} != {reference.rows}"
    for index, (got, expected) in enumerate(zip(rows, reference.rows)):
        assert got == expected, f"row {index}: {got!r} != {expected!r}"
    assert csv == reference.csv
