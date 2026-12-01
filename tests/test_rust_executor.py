"""A realized record runs in Rust alone: the plan is Python's, and so is the run (spec §4.10, bead 4fhq.73).

``hisim_rust_engine.plan_of_record`` (``rust/executor``) reads a golden setup's realized record and parameters, asks
every component for its declaration, plans the wiring, computes the loop plan and writes every component's whole
hand-over, the weather's first so the building and the PV read its key digest (D20). The oracle is
:func:`hisim.rust_engine.rust_loop.plan_of` of the same setup built and prepared by Python with every twin switched on:
the two plans are compared component by component, hand-overs field by field. ``hisim_rust_engine.run_plan`` then runs
the Rust plan, and its rows and pass counts are compared with the engine's run of Python's plan, bit for bit.

A setup runs only when every class it holds has a Rust component (``hisim_rust_engine.native_twins``); the others are
skipped. The cache entries Python computes lazily are filed first (:func:`fill_the_cache`), as any Python run of the
setup files them. A component whose Rust type does not declare yet (bead 4fhq.72) is given Python's declaration
(:func:`tests.rust_references.declarations.declaration_of`, taken before the planner grows ports), so the rest of the
path is checked while the declarations are written; ``HISIM_EXECUTOR_DECLARATIONS=rust`` gives none, so every
declaration must be Rust's. The module is skipped when it is not installed, unless ``HISIM_EXECUTOR_REQUIRED`` is set.
"""

import functools
import glob
import importlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
import pytest

from hisim.calculation_scope import CalculationScope
from hisim.energy_system import wiring
from hisim.energy_system.executor import build_energy_system, write_records
from hisim.rust_engine import rust_loop, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_references import declarations
from tests.rust_references.realized_record import path_roots

ENGINE_MODULE = "hisim_rust_engine"
REQUIRED_VARIABLE = "HISIM_EXECUTOR_REQUIRED"
DECLARATIONS_VARIABLE = "HISIM_EXECUTOR_DECLARATIONS"
GOLDEN_SETUPS = sorted({Path(path).name.split("__")[0] for path in glob.glob("golden_references/*__full_year_900s.json")})
STEP_LENGTHS_IN_SECONDS = (900, 60)
RUN_SETUP = "household_heatpump_building_sizer"


def engine() -> Any:
    """The engine module, or the case skipped when it is not installed and not required."""
    if os.environ.get(REQUIRED_VARIABLE):
        return importlib.import_module(ENGINE_MODULE)
    return pytest.importorskip(ENGINE_MODULE)


@functools.lru_cache(maxsize=None)
def python_side(setup: str, seconds_per_timestep: int) -> Tuple[str, str, str, Dict[str, Any]]:
    """Build and prepare a golden setup with every twin switched on.

    Returns its realized record, its parameters, every component's declaration before the planner grew ports (JSON,
    by the component's name in the file) and ``plan_of`` with every registered twin native.
    """
    captured: Dict[str, Dict[str, Any]] = {}
    plan = wiring.WiringPlanner.plan

    def capturing_plan(planner: wiring.WiringPlanner) -> List[wiring.PlannedWire]:
        captured.update({name: declarations.declaration_of(component) for name, component in planner.components_by_name.items()})
        return plan(planner)

    previous = os.environ.get(twins.TWINS_VARIABLE)
    os.environ[twins.TWINS_VARIABLE] = "*"
    wiring.WiringPlanner.plan = capturing_plan  # type: ignore[method-assign,assignment]
    try:
        results = Path(tempfile.mkdtemp(prefix=f"executor_{setup}_{seconds_per_timestep}_"))
        with CalculationScope.open(label=setup, run_directory=str(results)):
            parameters = SimulationParameters.full_year(year=2021, seconds_per_timestep=seconds_per_timestep)
            parameters.result_directory = str(results)
            built = build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None)
            record_path, _, _, parameters_path = write_records(built, str(results))
            built.simulator.prepare_calculation()
            built.simulator.connect_all_components()
            fill_the_cache(built.simulator)
            python_plan = json.loads(rust_loop.plan_json(rust_loop.plan_of(built.simulator, list(engine().native_twins()))))
    finally:
        wiring.WiringPlanner.plan = plan  # type: ignore[method-assign]
        if previous is None:
            os.environ.pop(twins.TWINS_VARIABLE, None)
        else:
            os.environ[twins.TWINS_VARIABLE] = previous
    record_text = Path(record_path).read_text(encoding="utf-8")
    parameters_text = Path(parameters_path).read_text(encoding="utf-8")
    return record_text, parameters_text, json.dumps(captured), python_plan


def fill_the_cache(simulator: Any) -> None:
    """File the prepared data Python computes lazily, at a component's first step, so a run that only reads finds it.

    The building fetches its solar gains at its first step; a Rust building reads the entry by its key and does not
    compute a missing one yet (bead 4fhq.64). Any Python run of the setup files the same entry.
    """
    for wrapper in simulator.wrapped_components:
        component = wrapper.my_component
        if getattr(component, "solar_heat_gain_through_windows", "absent") is None:
            component.solar_heat_gain_through_windows = component.fetch_solar_heat_gains_through_windows()


def rust_plan(setup: str, seconds_per_timestep: int) -> Dict[str, Any]:
    """The plan ``plan_of_record`` writes from the setup's realized record, on Python's machine directories."""
    record_text, parameters_text, declared, python_plan = python_side(setup, seconds_per_timestep)
    machine = python_plan["components"][0]["native"]["handover"]["simulation_parameters"]
    given = "{}" if os.environ.get(DECLARATIONS_VARIABLE) == "rust" else declared
    text = engine().plan_of_record(record_text, parameters_text, json.dumps(path_roots()), list(machine["cache_directories"]),
                                   machine["inputs_directory"], given)
    plan: Dict[str, Any] = json.loads(text)
    return plan


def all_native(setup: str) -> bool:
    """Whether every class of the setup has a Rust component the engine runs natively."""
    registered = {spec.class_path for name, spec in twins.TWINS.items() if name in set(engine().native_twins())}
    record_text, _, _, _ = python_side(setup, 900)
    classes = [line.split(":", 1)[1].strip() for line in record_text.splitlines() if line.strip().startswith("class:")]
    return all(class_path in registered for class_path in classes)


def differences(expected: Any, got: Any, path: str = "") -> List[str]:
    """Every path where two JSON values differ, for a message that names them instead of dumping both."""
    if isinstance(expected, dict) and isinstance(got, dict):
        found = []
        for key in sorted(set(expected) | set(got)):
            if key not in got or key not in expected:
                found.append(f"{path}.{key}: only in {'Python' if key in expected else 'Rust'}")
            else:
                found.extend(differences(expected[key], got[key], f"{path}.{key}"))
        return found
    if isinstance(expected, list) and isinstance(got, list) and len(expected) == len(got):
        return [difference for index, (one, other) in enumerate(zip(expected, got)) for difference in differences(one, other, f"{path}[{index}]")]
    return [] if expected == got else [f"{path}: Python {json.dumps(expected)[:200]} Rust {json.dumps(got)[:200]}"]


CASES = [(setup, step) for setup in GOLDEN_SETUPS for step in STEP_LENGTHS_IN_SECONDS]


@pytest.mark.system_setups
@pytest.mark.parametrize("setup,step", CASES)
def test_the_plan_of_a_realized_record_is_python_s(setup: str, step: int) -> None:
    """The Rust plan of the realized record equals ``plan_of`` of the same setup built by Python, hand-overs included."""
    if not all_native(setup):
        pytest.skip(f"{setup} holds a class without a Rust component")
    _, _, _, python_plan = python_side(setup, step)
    found = differences(python_plan, rust_plan(setup, step))
    assert not found, f"{setup} at {step} s: {len(found)} differences:\n" + "\n".join(found[:40])


@pytest.mark.system_setups
def test_a_realized_record_runs_in_rust_as_python_s_plan_runs() -> None:
    """The heat-pump household's record, planned and run in Rust, gives the rows and pass counts of Python's plan."""
    module = engine()
    _, _, _, python_plan = python_side(RUN_SETUP, 900)
    expected_data, expected_passes = module.run_plan(json.dumps(python_plan))
    data, passes = module.run_plan(json.dumps(rust_plan(RUN_SETUP, 900)))
    shape = (python_plan["timesteps"], python_plan["number_of_values"])
    expected_rows = np.frombuffer(expected_data, dtype=np.float64).reshape(shape)
    rows = np.frombuffer(data, dtype=np.float64).reshape(shape)
    assert list(passes) == list(expected_passes)
    assert np.array_equal(rows.view(np.uint64), expected_rows.view(np.uint64)), "the rows differ in their bits"
