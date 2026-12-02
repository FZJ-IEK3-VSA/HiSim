"""Rust's ``all_kpis.json`` is Python's: the same text, every number within the golden tolerance.

The oracle (:mod:`tests.rust_references.all_kpis`) records, for the first week of every golden setup at 900 s and the
heat-pump household's year, what ``KpiGenerator`` read and the ``all_kpis.json`` Python wrote.
``hisim_rust_engine.all_kpis_json(components_json, outputs_json, columns, timesteps, seconds_per_timestep,
buildings_json, multiple_buildings, opex_inputs_json, capex_inputs_json)`` is given the same and must answer the file's
text. The two texts are compared token by token: everything but the numbers byte for byte (keys and their order,
strings with their escapes, indentation, ``NaN``), every number within the golden gate's tolerance, and a number that is
the same float written as Python writes it.

The engine module is skipped when it lacks the function, unless ``HISIM_ALL_KPIS_REQUIRED`` is set;
``HISIM_ALL_KPIS_SETUPS`` narrows the setups.
"""

import functools
import importlib
import math
import os
import re
from typing import Any, List, Tuple

import pytest

from hisim.simulationparameters import SimulationParameters
from tests.rust_references import all_kpis
from tests.rust_twins.test_kpis import ABS_TOL, REL_TOL
from tests.test_rust_wiring import GOLDEN_SETUPS

pytestmark = pytest.mark.system_setups

REQUIRED_VARIABLE = "HISIM_ALL_KPIS_REQUIRED"
SETUPS_VARIABLE = "HISIM_ALL_KPIS_SETUPS"
FULL_YEAR_SETUP = "household_heatpump_building_sizer"
ENGINE_MODULE = "hisim_rust_engine"

#: A JSON string (kept whole, so the digits inside it are not numbers) or a number as Python's ``json`` writes it.
TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|-?Infinity|NaN|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?')


def cases() -> List[Tuple[str, str]]:
    """The runs compared: every golden setup's first week, and the heat-pump household's year."""
    named = [name for name in os.environ.get(SETUPS_VARIABLE, "").split(",") if name]
    setups = named or GOLDEN_SETUPS
    runs = [(setup, "one_week") for setup in setups]
    if FULL_YEAR_SETUP in setups:
        runs.append((FULL_YEAR_SETUP, "full_year"))
    return runs


@functools.lru_cache(maxsize=None)
def run_of(setup: str, window: str) -> all_kpis.RunKpis:
    """The oracle's capture of one run."""
    parameters = (SimulationParameters.full_year if window == "full_year" else SimulationParameters.one_week_only)(
        year=2021, seconds_per_timestep=900
    )
    return all_kpis.capture(setup, parameters)


def port() -> Any:
    """The engine module's ``all_kpis_json``; the case is skipped when it does not exist, unless required."""
    try:
        function = getattr(importlib.import_module(ENGINE_MODULE), "all_kpis_json", None)
    except ImportError:
        function = None
    if function is None:
        if os.environ.get(REQUIRED_VARIABLE):
            pytest.fail(f"{ENGINE_MODULE}.all_kpis_json does not exist")
        pytest.skip(f"{ENGINE_MODULE}.all_kpis_json does not exist")
    return function


def split(text: str) -> Tuple[str, List[str]]:
    """The text with every number replaced by ``#``, and the numbers in their order."""
    numbers: List[str] = []

    def replace(match: "re.Match[str]") -> str:
        token = match.group(0)
        if token.startswith('"'):
            return token
        numbers.append(token)
        return "#"

    return TOKEN.sub(replace, text), numbers


def line_of(skeleton: str, index: int) -> str:
    """The line of the skeleton that holds its ``index``-th number, to name a differing number's place."""
    position = [match.start() for match in re.finditer("#", skeleton)][index]
    start = skeleton.rfind("\n", 0, position) + 1
    end = skeleton.find("\n", position)
    return skeleton[start:end].strip()


def same_number(got: str, expected: str) -> bool:
    """Whether two number tokens are within the golden tolerance, NaN matching NaN."""
    got_value, expected_value = float(got), float(expected)
    if math.isnan(expected_value) or math.isnan(got_value):
        return math.isnan(expected_value) and math.isnan(got_value)
    return math.isclose(got_value, expected_value, rel_tol=REL_TOL, abs_tol=ABS_TOL)


def assert_same_all_kpis(text: str, expected_text: str, place: str) -> None:
    """Two ``all_kpis.json`` texts are the same file: everything but the numbers byte for byte, every number within the
    tolerance, and a number that is the same float written the same."""
    got_skeleton, got_numbers = split(text)
    expected_skeleton, expected_numbers = split(expected_text)
    if got_skeleton != expected_skeleton:
        got_lines, expected_lines = got_skeleton.splitlines(), expected_skeleton.splitlines()
        first = next(
            (index for index, pair in enumerate(zip(got_lines, expected_lines)) if pair[0] != pair[1]),
            min(len(got_lines), len(expected_lines)),
        )
        got_line = got_lines[first] if first < len(got_lines) else "<end>"
        expected_line = expected_lines[first] if first < len(expected_lines) else "<end>"
        pytest.fail(f"{place}, line {first + 1}: {got_line!r} != {expected_line!r}")
    for index, (got, expected) in enumerate(zip(got_numbers, expected_numbers)):
        where = f"{place}, {line_of(expected_skeleton, index)}"
        assert same_number(got, expected), f"{where}: {got} != {expected}"
        if float(got) == float(expected) or (math.isnan(float(got)) and math.isnan(float(expected))):
            assert got == expected, f"{where}: the same number written {got} instead of {expected}"


@pytest.mark.parametrize("setup,window", cases())
def test_the_rust_all_kpis_json_is_python_s(setup: str, window: str) -> None:
    """The file's text equals Python's but for numbers within the tolerance."""
    function = port()
    run = run_of(setup, window)
    text = function(
        run.components_json,
        run.outputs_json,
        run.columns,
        run.timesteps,
        run.seconds_per_timestep,
        run.buildings_json,
        run.multiple_buildings,
        run.opex_inputs_json,
        run.capex_inputs_json,
    )
    assert_same_all_kpis(text, run.all_kpis_text, f"{setup} ({window})")
