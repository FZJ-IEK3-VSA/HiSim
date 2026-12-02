"""Rust's cost and emission entries of a building are Python's: the same entries, in the same order, from the same run.

The oracle (:mod:`tests.rust_references.cost_kpis`) records, for the first week of every golden setup at 900 s, the
heat-pump household's year and that household's week without the two cost tables, what
``read_opex_and_capex_costs_from_results`` read -- the building's collection and the inputs of the cost tables whose
files existed -- and the entries it added. ``hisim_rust_engine.cost_kpi_entries(collection_json, building,
multiple_buildings, opex_inputs_json, capex_inputs_json)`` is given the same and must answer the added ``[key, entry]``
pairs as JSON, equal to Python's within the golden tolerance, a NaN or ``None`` written as ``null``.

The engine module is skipped when it lacks the function, unless ``HISIM_COST_KPIS_REQUIRED`` is set;
``HISIM_COST_KPIS_SETUPS`` narrows the setups.
"""

import functools
import importlib
import json
import os
from typing import Any, List, Tuple

import pytest

from hisim.simulationparameters import SimulationParameters
from tests.rust_references import cost_kpis
from tests.rust_references.general_kpis import finite
from tests.rust_twins.test_kpis import close
from tests.test_rust_wiring import GOLDEN_SETUPS

pytestmark = pytest.mark.system_setups

REQUIRED_VARIABLE = "HISIM_COST_KPIS_REQUIRED"
SETUPS_VARIABLE = "HISIM_COST_KPIS_SETUPS"
FULL_YEAR_SETUP = "household_heatpump_building_sizer"
ENGINE_MODULE = "hisim_rust_engine"


def cases() -> List[Tuple[str, str]]:
    """The runs compared: every golden setup's week, the heat-pump household's year and its week without tables."""
    named = [name for name in os.environ.get(SETUPS_VARIABLE, "").split(",") if name]
    setups = named or GOLDEN_SETUPS
    runs = [(setup, "one_week") for setup in setups]
    if FULL_YEAR_SETUP in setups:
        runs += [(FULL_YEAR_SETUP, "full_year"), (FULL_YEAR_SETUP, "one_week_without_tables")]
    return runs


@functools.lru_cache(maxsize=None)
def run_of(setup: str, window: str) -> cost_kpis.RunCosts:
    """The oracle's capture of one run."""
    parameters = (SimulationParameters.full_year if window == "full_year" else SimulationParameters.one_week_only)(
        year=2021, seconds_per_timestep=900
    )
    return cost_kpis.capture(setup, parameters, with_tables=window != "one_week_without_tables")


def port() -> Any:
    """The engine module's ``cost_kpi_entries``; the case is skipped when it does not exist, unless required."""
    try:
        function = getattr(importlib.import_module(ENGINE_MODULE), "cost_kpi_entries", None)
    except ImportError:
        function = None
    if function is None:
        if os.environ.get(REQUIRED_VARIABLE):
            pytest.fail(f"{ENGINE_MODULE}.cost_kpi_entries does not exist")
        pytest.skip(f"{ENGINE_MODULE}.cost_kpi_entries does not exist")
    return function


@pytest.mark.parametrize("setup,window", cases())
def test_the_rust_cost_entries_are_python_s(setup: str, window: str) -> None:
    """Every building's added entries equal Python's, key, order and value."""
    function = port()
    run = run_of(setup, window)
    assert run.buildings, f"{setup}: Python read no building's costs"
    for building in run.buildings:
        got = json.loads(
            function(
                cost_kpis.collection_json(building),
                building.building,
                run.multiple_buildings,
                building.opex_inputs_json,
                building.capex_inputs_json,
            )
        )
        expected = finite([[key, entry] for key, entry in building.added])
        close(got, expected, f"{setup} ({window}), {building.building}")
