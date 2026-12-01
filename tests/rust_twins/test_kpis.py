"""Every whole component reports Python's KPI entries, opex and capex from Rust (bead 4fhq.37.2).

A run without Python computes its KPIs in Rust; every component's part is its ``ComponentKpis``
(``hisim_postprocessing::component``). The oracle (``tests/rust_references/kpis.py``) runs a golden setup in Python up
to its post-processing: one week of every golden setup at 900 s, and the whole year of the heat-pump household, whose
KPIs RenoVisor reads. For every component a twin mirrors, the twin is built from the component's whole hand-over and
given its state at the end of the run, and its ``component_kpi_entries``, ``get_cost_opex`` and ``capital_cost_data``
are compared with Python's: the same entries in the same order, every number within the golden gate's tolerance
(``hisim/postprocessing/kpi_computation/tolerances.py``), and the same exception class where Python raises.

A twin that still refuses with ``NotImplementedError`` where Python answers is skipped, unless ``HISIM_KPIS_REQUIRED``
names it (comma separated, or ``*``), which its conversion's gate sets; ``HISIM_KPIS_TWINS`` limits the cases to those
twins and ``HISIM_KPIS_SETUPS`` to those setups.
"""

import functools
import importlib
import importlib.util
import json
import math
import os
from typing import Any, Dict, List, Tuple

import pytest

from hisim.postprocessing.kpi_computation.tolerances import ABS_TOL, REL_TOL
from hisim.rust_engine import twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_references import kpis
from tests.test_rust_wiring import GOLDEN_SETUPS

#: Twins whose Rust KPIs must exist: comma separated names, or ``*``.
REQUIRED_VARIABLE = "HISIM_KPIS_REQUIRED"
#: Twins the cases are limited to: comma separated names; every twin when unset.
TWINS_VARIABLE = "HISIM_KPIS_TWINS"
#: Setups the cases are limited to: comma separated names; every golden setup when unset.
SETUPS_VARIABLE = "HISIM_KPIS_SETUPS"

#: The setup whose whole year RenoVisor reads.
FULL_YEAR_SETUP = "household_heatpump_building_sizer"


def names_in(variable: str) -> List[str]:
    """The comma separated names of an environment variable."""
    return [name for name in os.environ.get(variable, "").split(",") if name]


def required(twin: str) -> bool:
    """Whether the twin's Rust KPIs must exist."""
    names = names_in(REQUIRED_VARIABLE)
    return "*" in names or twin in names


def cases() -> List[Tuple[str, str]]:
    """The runs compared: every golden setup's first week, and the heat-pump household's year."""
    setups = names_in(SETUPS_VARIABLE) or GOLDEN_SETUPS
    runs = [(setup, "one_week") for setup in setups]
    if FULL_YEAR_SETUP in setups:
        runs.append((FULL_YEAR_SETUP, "full_year"))
    return runs


@functools.lru_cache(maxsize=None)
def run_of(setup: str, window: str) -> kpis.RunReference:
    """The oracle's capture of one run."""
    parameters = (SimulationParameters.full_year if window == "full_year" else SimulationParameters.one_week_only)(
        year=2021, seconds_per_timestep=900
    )
    return kpis.capture(setup, parameters)


def close(got: Any, expected: Any, place: str) -> None:
    """Assert two JSON values equal, every number within the golden gate's tolerance."""
    if isinstance(expected, bool) or isinstance(got, bool):
        assert got == expected, place
    elif isinstance(expected, (int, float)) and isinstance(got, (int, float)):
        assert math.isclose(got, expected, rel_tol=REL_TOL, abs_tol=ABS_TOL), f"{place}: {got} != {expected}"
    elif isinstance(expected, dict) and isinstance(got, dict):
        assert list(got) == list(expected), f"{place}: keys {list(got)} != {list(expected)}"
        for key, value in expected.items():
            close(got[key], value, f"{place}.{key}")
    elif isinstance(expected, list) and isinstance(got, list):
        assert len(got) == len(expected), f"{place}: {len(got)} entries != {len(expected)}: {got} != {expected}"
        for index, (got_item, expected_item) in enumerate(zip(got, expected)):
            close(got_item, expected_item, f"{place}[{index}]")
    else:
        assert got == expected, f"{place}: {got!r} != {expected!r}"


def answer(call: Any, *arguments: Any) -> Dict[str, Any]:
    """What a twin's call answers, in the oracle's form: its JSON value, or the Python class its refusal names."""
    try:
        return {"value": json.loads(call(*arguments))}
    except ValueError as refusal:
        class_name, _, message = str(refusal).partition(": ")
        return {"error": class_name, "message": message}


def compare(got: Dict[str, Any], expected: Dict[str, Any], twin: str, place: str) -> None:
    """Compare one answer; a twin that has not ported the method yet is skipped unless required."""
    if got.get("error") == "NotImplementedError" and expected.get("error") != "NotImplementedError" and not required(twin):
        pytest.skip(f"{place}: {twins.TWINS[twin].module} has not ported it yet")
    if "error" in expected:
        assert got.get("error") == expected["error"], f"{place}: Python raised {expected}, Rust answered {got}"
        return
    assert "error" not in got, f"{place}: Rust refused: {got}"
    close(got["value"], expected["value"], place)


def rust_module(twin: str) -> Any:
    """The twin's Rust module; the case is skipped when it is not built, unless the twin is required."""
    module = twins.TWINS[twin].module
    if importlib.util.find_spec(module) is None and not required(twin):
        pytest.skip(f"{module} is not built")
    return importlib.import_module(module)


@pytest.mark.system_setups
@pytest.mark.parametrize("twin", names_in(TWINS_VARIABLE) or sorted(twins.TWINS))
def test_the_rust_kpis_and_costs_are_python_s(twin: str) -> None:
    """Every instance of the twin's class in every compared run reports Python's entries, opex and capex."""
    module = rust_module(twin)
    instances = 0
    for setup, window in cases():
        run = run_of(setup, window)
        for reference in run.components:
            if reference.twin != twin:
                continue
            place = f"{setup} ({window}): {reference.component_name}"
            rust = module.Twin(reference.handover_json)
            rust.set_state(reference.state)
            results = (run.outputs_json, run.columns, run.timesteps)
            compare(answer(rust.component_kpi_entries, reference.source_json, *results), reference.entries, twin, f"{place} entries")
            compare(answer(rust.get_cost_opex, *results), reference.opex, twin, f"{place} opex")
            compare(answer(rust.capital_cost_data), reference.capex, twin, f"{place} capex")
            instances += 1
    if instances == 0:
        pytest.skip(f"no compared run holds {twins.TWINS[twin].class_path}")
