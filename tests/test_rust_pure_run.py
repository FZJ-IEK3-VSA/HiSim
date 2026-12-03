"""The heat-pump household runs in Rust alone from its two files: the plan of the authored file is Python's, and a run's
``all_kpis.json`` is Python's (spec §4.10, bead 4fhq.38).

Three steps of the run without Python are compared here, each against Python's own run of the same setup:

- ``hisim_rust_engine.plan_of_authored(file_text, parameters_text, path_roots_json, cache_directories,
  inputs_directory)`` configures the authored energy-system file (bead 4fhq.36.2), sizes it (4fhq.36.3, .36.4) and
  plans it as :func:`hisim_rust_engine.plan_of_record` plans the realized record Python writes for it (4fhq.73). Its
  plan must equal Python's ``plan_of`` of the same setup, hand-overs included (the oracle of
  :mod:`tests.test_rust_executor`), for every setup the Rust sizing covers and the household's grouped twin, whose
  groups and variants are expanded first (4fhq.36.1), at 900 s and 60 s.
- ``hisim_rust_engine.all_kpis_of_record(record_text, parameters_text, path_roots_json, cache_directories,
  inputs_directory)`` plans the realized record, runs it, gathers every component's KPI entries and cost inputs from the
  Rust components and writes ``all_kpis.json`` as Python's post-processing does (4fhq.37.6). Its text must equal the file
  Python writes for the same run (:func:`tests.rust_references.all_kpis.capture`), compared as
  :func:`tests.rust_twins.test_all_kpis.assert_same_all_kpis` compares: everything but the numbers byte for byte, every
  number within the golden tolerance. The run is the household's week and its full year at 900 s with the goldens'
  post-processing options.
- ``hisim_rust_engine.all_kpis_of_authored(file_text, parameters_text, path_roots_json, cache_directories,
  inputs_directory)`` is the whole run without Python: it configures and sizes the authored file as
  ``plan_of_authored`` does, then runs and post-processes it as ``all_kpis_of_record`` does. Its text must equal the
  same file Python writes, for the same two windows. ``rust/executor/src/bin/hisim_main.rs`` is this run as a program.

The realized record and its parameters come from Python building the setup with the goldens' options; the cache entries
Python computes lazily are filed first (:func:`tests.test_rust_executor.fill_the_cache`). The module is skipped when the
engine lacks a function, unless ``HISIM_PURE_RUN_REQUIRED`` is set.
"""

import functools
import importlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import build_energy_system, write_records
from hisim.simulationparameters import SimulationParameters
from hisim.utils import get_input_directory
from tests.rust_references import all_kpis
from tests.rust_references.realized_record import path_roots
from tests.rust_twins.test_all_kpis import assert_same_all_kpis
from tests.rust_twins.test_sized_system import heat_pump_setups
from tests.test_rust_executor import STEP_LENGTHS_IN_SECONDS, all_native, differences, fill_the_cache, python_side

pytestmark = pytest.mark.system_setups

ENGINE_MODULE = "hisim_rust_engine"
REQUIRED_VARIABLE = "HISIM_PURE_RUN_REQUIRED"
RUN_SETUP = "household_heatpump_building_sizer"
WINDOWS = ("one_week", "full_year")


def port(name: str) -> Any:
    """One function of the engine module; the case is skipped when it does not exist, unless required."""
    try:
        function = getattr(importlib.import_module(ENGINE_MODULE), name, None)
    except ImportError:
        function = None
    if function is None:
        if os.environ.get(REQUIRED_VARIABLE):
            pytest.fail(f"{ENGINE_MODULE}.{name} does not exist")
        pytest.skip(f"{ENGINE_MODULE}.{name} does not exist")
    return function


def parameters_of(window: str) -> SimulationParameters:
    """The run's parameters at 900 s with the goldens' post-processing options."""
    parameters = (SimulationParameters.full_year if window == "full_year" else SimulationParameters.one_week_only)(
        year=2021, seconds_per_timestep=900
    )
    for option in all_kpis.GOLDEN_OPTIONS:
        if option not in parameters.post_processing_options:
            parameters.post_processing_options.append(option)
    return parameters


def machine_of(parameters: SimulationParameters) -> Tuple[List[str], str]:
    """The two entries a run's parameters leave to the machine: its cache directories and its inputs directory."""
    return [str(directory) for directory in parameters.cache_locations().directories], get_input_directory()


@functools.lru_cache(maxsize=None)
def realized_side(setup: str, window: str) -> Tuple[str, str, List[str], str]:
    """Build and prepare a setup in Python with the goldens' options: its realized record, its parameters and the
    machine's cache and inputs directories, the lazily computed cache entries filed."""
    results = Path(tempfile.mkdtemp(prefix=f"pure_run_{setup}_{window}_"))
    with CalculationScope.open(label=setup, run_directory=str(results)):
        parameters = parameters_of(window)
        parameters.result_directory = str(results)
        built = build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None)
        record_path, _, _, parameters_path = write_records(built, str(results))
        built.simulator.prepare_calculation()
        built.simulator.connect_all_components()
        fill_the_cache(built.simulator)
        cache_directories, inputs_directory = machine_of(parameters)
    return (
        Path(record_path).read_text(encoding="utf-8"),
        Path(parameters_path).read_text(encoding="utf-8"),
        cache_directories,
        inputs_directory,
    )


@functools.lru_cache(maxsize=None)
def python_all_kpis(setup: str, window: str) -> str:
    """The ``all_kpis.json`` Python writes for the run."""
    return all_kpis.capture(setup, parameters_of(window)).all_kpis_text


#: The grouped twins whose expanded file holds only the household's classes (bead 4fhq.36.1).
GROUPED_SETUPS = ["household_heatpump_building_sizer.grouped"]
PLAN_CASES = [(setup, step) for setup in heat_pump_setups() + GROUPED_SETUPS for step in STEP_LENGTHS_IN_SECONDS]


@pytest.mark.parametrize("setup,step", PLAN_CASES)
def test_the_plan_of_an_authored_file_is_python_s(setup: str, step: int) -> None:
    """The Rust plan of the authored file equals ``plan_of`` of the same setup built by Python, hand-overs included."""
    function = port("plan_of_authored")
    if not all_native(setup):
        pytest.skip(f"{setup} holds a class without a Rust component")
    _, parameters_text, _, python_plan = python_side(setup, step)
    machine = python_plan["components"][0]["native"]["handover"]["simulation_parameters"]
    file_text = Path(f"energy_systems/{setup}.energy_system.yaml").read_text(encoding="utf-8")
    plan: Dict[str, Any] = json.loads(
        function(file_text, parameters_text, json.dumps(path_roots()), list(machine["cache_directories"]), machine["inputs_directory"])
    )
    found = differences(python_plan, plan)
    assert not found, f"{setup} at {step} s: {len(found)} differences:\n" + "\n".join(found[:40])


@pytest.mark.parametrize("window", WINDOWS)
def test_a_realized_record_run_in_rust_writes_python_s_all_kpis(window: str) -> None:
    """The household's record, planned, run and post-processed in Rust, writes Python's ``all_kpis.json``."""
    function = port("all_kpis_of_record")
    record_text, parameters_text, cache_directories, inputs_directory = realized_side(RUN_SETUP, window)
    text = function(record_text, parameters_text, json.dumps(path_roots()), cache_directories, inputs_directory)
    assert_same_all_kpis(text, python_all_kpis(RUN_SETUP, window), f"{RUN_SETUP} ({window})")


@pytest.mark.parametrize("window", WINDOWS)
def test_an_authored_file_run_in_rust_writes_python_s_all_kpis(window: str) -> None:
    """The household's authored file, configured, sized, planned, run and post-processed in Rust, writes Python's
    ``all_kpis.json``."""
    function = port("all_kpis_of_authored")
    _, parameters_text, cache_directories, inputs_directory = realized_side(RUN_SETUP, window)
    file_text = Path(f"energy_systems/{RUN_SETUP}.energy_system.yaml").read_text(encoding="utf-8")
    text = function(file_text, parameters_text, json.dumps(path_roots()), cache_directories, inputs_directory)
    assert_same_all_kpis(text, python_all_kpis(RUN_SETUP, window), f"{RUN_SETUP} authored ({window})")
