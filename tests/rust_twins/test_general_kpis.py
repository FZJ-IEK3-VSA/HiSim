"""Rust's general KPIs of a building are Python's: the same entries, in the same order, from the same run.

The oracle (:mod:`tests.rust_references.general_kpis`) records, for the first week of every golden setup at 900 s and
the heat-pump household's year, what ``KpiGenerator.create_kpi_collection`` reads before the cost tables and the
entries it adds. ``hisim_rust_engine.general_kpi_entries(outputs_json, columns, timesteps, seconds_per_timestep,
building, prior_json)`` is given the same and must answer the added ``[key, entry]`` pairs as JSON, equal to Python's
within the golden tolerance, a NaN written as ``null``.

The engine module is skipped when it lacks the function, unless ``HISIM_GENERAL_KPIS_REQUIRED`` is set;
``HISIM_GENERAL_KPIS_SETUPS`` narrows the setups.
"""

import functools
import importlib
import json
import os
from typing import Any, List, Tuple

import pytest

from hisim.simulationparameters import SimulationParameters
from tests.rust_references import general_kpis
from tests.rust_twins.test_kpis import close
from tests.test_rust_wiring import GOLDEN_SETUPS

pytestmark = pytest.mark.system_setups

REQUIRED_VARIABLE = "HISIM_GENERAL_KPIS_REQUIRED"
SETUPS_VARIABLE = "HISIM_GENERAL_KPIS_SETUPS"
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
def run_of(setup: str, window: str) -> general_kpis.RunReference:
    """The oracle's capture of one run."""
    parameters = (SimulationParameters.full_year if window == "full_year" else SimulationParameters.one_week_only)(
        year=2021, seconds_per_timestep=900
    )
    return general_kpis.capture(setup, parameters)


def port() -> Any:
    """The engine module's ``general_kpi_entries``; the case is skipped when it does not exist, unless required."""
    try:
        function = getattr(importlib.import_module(ENGINE_MODULE), "general_kpi_entries", None)
    except ImportError:
        function = None
    if function is None:
        if os.environ.get(REQUIRED_VARIABLE):
            pytest.fail(f"{ENGINE_MODULE}.general_kpi_entries does not exist")
        pytest.skip(f"{ENGINE_MODULE}.general_kpi_entries does not exist")
    return function


@pytest.mark.parametrize("setup,window", cases())
def test_the_rust_general_kpis_are_python_s(setup: str, window: str) -> None:
    """Every building's added entries equal Python's, key, order and value."""
    function = port()
    run = run_of(setup, window)
    assert run.buildings, f"{setup}: Python computed no building's general KPIs"
    for building in run.buildings:
        got = json.loads(
            function(run.outputs_json, run.columns, run.timesteps, run.seconds_per_timestep, building.building,
                     general_kpis.prior_json(building))
        )
        expected = general_kpis.finite([[key, entry] for key, entry in building.added])
        close(got, expected, f"{setup} ({window}), {building.building}")
