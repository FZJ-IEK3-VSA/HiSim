"""Rust writes a run's two records as Python does: ``realized.energy_system.yaml`` and ``realized.simulation.yaml``,
byte for byte (bead 4fhq.36.5).

A run writes, beside its results, the realized record of what it built (every component's complete configuration,
annotated with where each value came from: its preset, an override, a sizing law and the facts it read) and the
parameters it was given (:func:`hisim.energy_system.executor.write_records`). RenoVisor reads the record, and the two
files together re-run the calculation.

- ``hisim_rust_engine.realized_record_text(file_text, source_path, path_roots_json, version)`` configures and sizes an
  authored file in Rust and must answer the record Python writes for the same file: every setup built from the heat-pump
  household's classes (:func:`tests.rust_twins.test_sized_system.heat_pump_setups`) and the household's grouped twin,
  whose groups and variants are expanded first (bead 4fhq.36.1). ``source_path`` is the file's path as the run was given
  it, which the record names. ``version`` is what the header
  line names (:meth:`hisim.energy_system.metadata.RunMetadata.hisim_version`), passed in so the record does not depend on
  the machine.
- ``hisim_rust_engine.realized_parameters_text(parameters_text)`` reads a simulation-parameters file and must answer
  the ``realized.simulation.yaml`` Python writes for a run given it, for every file of ``simulation_parameters/``.

The module is skipped when the engine lacks a function, unless ``HISIM_REALIZED_RECORDS_REQUIRED`` is set.
"""

import functools
import glob
import importlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, List

import pytest

from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system, write_records
from hisim.energy_system.metadata import RunMetadata
from hisim.energy_system.parameters_format import ParameterFileWriter, ParameterNormalisation
from hisim.simulationparameters import SimulationParameters
from tests.rust_references.realized_record import path_roots
from tests.rust_twins.test_sized_system import heat_pump_setups

pytestmark = pytest.mark.system_setups

ENGINE_MODULE = "hisim_rust_engine"
REQUIRED_VARIABLE = "HISIM_REALIZED_RECORDS_REQUIRED"
PARAMETER_FILES = sorted(glob.glob("simulation_parameters/*.simulation.yaml"))
#: The grouped twins whose expanded file holds only the household's classes (bead 4fhq.36.1).
GROUPED_SETUPS = ["household_heatpump_building_sizer.grouped"]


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


@functools.lru_cache(maxsize=None)
def python_record(setup: str) -> str:
    """The realized record Python writes for a setup's authored file."""
    results = Path(tempfile.mkdtemp(prefix=f"realized_{setup}_"))
    with CalculationScope.open(label=setup, run_directory=str(results)):
        parameters = SimulationParameters.one_week_only(year=2021, seconds_per_timestep=900)
        parameters.result_directory = str(results)
        built = build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None)
        record_path, _, _, _ = write_records(built, str(results))
    return Path(record_path).read_text(encoding="utf-8")


def python_parameters(path: str) -> str:
    """The ``realized.simulation.yaml`` Python writes for a run given a parameters file."""
    parameters = SimulationParametersReader.read(Path(path))
    return ParameterFileWriter.text(ParameterNormalisation.normalise(parameters), ParameterFileWriter.RUN_HEADER)


def first_difference(got: str, expected: str) -> str:
    """The first line where two texts part, for a message that names it instead of dumping both."""
    got_lines: List[str] = got.splitlines()
    expected_lines: List[str] = expected.splitlines()
    for index, (one, other) in enumerate(zip(got_lines, expected_lines)):
        if one != other:
            return f"line {index + 1}: {one!r} != {other!r}"
    return f"{len(got_lines)} lines != {len(expected_lines)} lines, or the line endings differ"


@pytest.mark.parametrize("setup", heat_pump_setups() + GROUPED_SETUPS)
def test_rust_writes_the_realized_record_python_writes(setup: str) -> None:
    """The record of the authored file equals Python's, byte for byte."""
    function = port("realized_record_text")
    source = f"energy_systems/{setup}.energy_system.yaml"
    expected = python_record(setup)
    got = function(Path(source).read_text(encoding="utf-8"), source, json.dumps(path_roots()), RunMetadata.hisim_version())
    assert got == expected, f"{setup}: {first_difference(got, expected)}"


@pytest.mark.parametrize("path", PARAMETER_FILES)
def test_rust_writes_the_realized_parameters_python_writes(path: str) -> None:
    """The run's parameter record of a parameters file equals Python's, byte for byte."""
    function = port("realized_parameters_text")
    expected = python_parameters(path)
    got = function(Path(path).read_text(encoding="utf-8"))
    assert got == expected, f"{path}: {first_difference(got, expected)}"
