"""The loop plan computed from a wired system agrees with Python's: slots, input sources, evaluation order, limits.

A run without Python computes the loop plan itself from the components it built and the wires it made
(``tests/rust_references/wired_system.py``, bead 4fhq.35). Every case runs as each implementation:

- ``standin``: :func:`tests.rust_references.wired_system.plan_from_wired_system`, the computation in Python from the JSON
  alone;
- ``rust``: the module ``hisim_rust_wiring`` (``rust/python/hisim-rust-wiring``), whose ``loop_plan(json) -> json``
  and ``evaluation_positions(kinds, sources) -> (positions, physics_cycles, l2_cycles)`` are the plain crate
  ``rust/hisim-wiring``'s. Skipped when the module is not installed, unless ``HISIM_WIRING_REQUIRED`` is set.

``HISIM_WIRING_IMPLEMENTATIONS`` (comma separated) limits the implementations, as a gate does. The oracle is Python's
own plan of a built simulator (:func:`~tests.rust_references.wired_system.loop_plan_of`) for every golden setup at 900 s
and 60 s, and :meth:`hisim.simulator.Simulator.evaluation_positions` for generated graphs.
"""

import glob
import importlib
import importlib.util
import json
import os
import random
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest

from hisim import component as cp
from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import build_energy_system
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from tests.rust_references import wired_system

#: The implementations every case runs as.
IMPLEMENTATIONS = tuple(name for name in os.environ.get("HISIM_WIRING_IMPLEMENTATIONS", "standin,rust").split(",") if name)

#: Set, the Rust module must be installed: a missing module fails instead of skipping.
REQUIRED_VARIABLE = "HISIM_WIRING_REQUIRED"

#: How many generated wired systems the plan is checked on; ``HISIM_WIRING_GENERATED_SYSTEMS`` raises it (a gate runs ten
#: times as many).
GENERATED_SYSTEMS = int(os.environ.get("HISIM_WIRING_GENERATED_SYSTEMS", "200"))

#: The Python module of the Rust implementation.
RUST_MODULE = "hisim_rust_wiring"

#: The setups with a full-year golden, whose recorded energy-system files the plans are built from.
GOLDEN_SETUPS = sorted({Path(path).name.split("__")[0] for path in glob.glob("golden_references/*__full_year_900s.json")})

#: The step lengths the golden setups are built at; the pass limit, and in some setups the sizing, follow them.
STEP_LENGTHS_IN_SECONDS = (900, 60)

#: The kind names of the simulator, in its evaluation order of kinds.
KIND_NAMES = tuple(kind.__name__ for kind in Simulator.EVALUATION_ORDER_OF_KINDS)


class Implementation:
    """One implementation of the plan computation, called with Python values."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.module: Any = None
        if name == "rust":
            if os.environ.get(REQUIRED_VARIABLE):
                self.module = importlib.import_module(RUST_MODULE)
            else:
                self.module = pytest.importorskip(RUST_MODULE)

    def loop_plan(self, wired: Dict[str, Any]) -> Dict[str, Any]:
        """The plan of a wired system."""
        if self.module is None:
            return wired_system.plan_from_wired_system(json.loads(json.dumps(wired)))
        plan: Dict[str, Any] = json.loads(self.module.loop_plan(json.dumps(wired)))
        return plan

    def evaluation_positions(self, kinds: Sequence[str], sources: Sequence[Sequence[int]]) -> Tuple[List[int], List[List[int]], List[List[int]]]:
        """The evaluation order of components of the given kinds and sources, with the physics and L2 cycles."""
        if self.module is None:
            kind_of = {kind.__name__: kind for kind in Simulator.EVALUATION_ORDER_OF_KINDS}
            order = Simulator.evaluation_positions([kind_of[kind] for kind in kinds], [frozenset(source) for source in sources])
            return list(order.positions), [list(cycle) for cycle in order.physics_cycles], [list(cycle) for cycle in order.l2_cycles]
        positions, physics_cycles, l2_cycles = self.module.evaluation_positions(list(kinds), [sorted(source) for source in sources])
        return list(positions), [list(cycle) for cycle in physics_cycles], [list(cycle) for cycle in l2_cycles]


def installed_implementations() -> List[str]:
    """The implementations a test that checks all of them in one case runs: a Rust module not installed is left out,
    unless ``HISIM_WIRING_REQUIRED`` asks for it, in which case its import fails the case."""
    return [name for name in IMPLEMENTATIONS if name != "rust" or os.environ.get(REQUIRED_VARIABLE) or importlib.util.find_spec(RUST_MODULE)]


@pytest.fixture(name="implementation", params=IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> Implementation:
    """The implementation under test."""
    return Implementation(str(request.param))


def built_golden(setup: str, seconds_per_timestep: int, directory: Path) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Build a golden setup's energy-system file, without running it; return its wired system and Python's plan."""
    results = directory / "results"
    with CalculationScope.open(label=setup, run_directory=str(results)):
        parameters = SimulationParameters.full_year(year=2021, seconds_per_timestep=seconds_per_timestep)
        parameters.result_directory = str(results)
        simulator = build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None).simulator
        # The inputs resolve to the outputs they read when the simulator connects them, first thing of a run
        simulator.connect_all_components()
        return wired_system.wired_system_of(simulator), wired_system.loop_plan_of(simulator)


# --- the golden setups ----------------------------------------------------------------------------------------------


@pytest.mark.system_setups
@pytest.mark.parametrize("step", STEP_LENGTHS_IN_SECONDS)
@pytest.mark.parametrize("setup", GOLDEN_SETUPS)
def test_the_plan_of_a_golden_setup_is_python_s(setup: str, step: int, tmp_path: Path) -> None:
    """The plan computed from the wired system equals the plan Python computes from the built simulator.

    Each setup is built once and checked with every implementation, so a parallel run builds it on one worker.
    """
    wired, expected = built_golden(setup, step, tmp_path)
    for name in installed_implementations():
        actual = Implementation(name).loop_plan(wired)
        for key, value in expected.items():
            assert actual[key] == value, f"{name}: {setup} at {step} s: {key} differs"
        assert set(actual) == set(expected), name


@pytest.mark.system_setups
def test_the_golden_setups_cover_what_the_plan_computes(tmp_path: Path) -> None:
    """The setups reach every kind; the generated cases cover the rest.

    No golden setup has an output standing for another component's class (``source_component_class``), so the rule
    that skips such an output is checked by the hand-made and generated systems below only.
    """
    wired = [built_golden(setup, 900, tmp_path / setup)[0] for setup in GOLDEN_SETUPS]
    assert {component["kind"] for system in wired for component in system["components"]} == set(KIND_NAMES)


# --- the evaluation order of generated graphs ------------------------------------------------------------------------


def random_graph(seed: int) -> Tuple[List[str], List[List[int]]]:
    """Kinds and sources of up to 14 components, dense enough for cycles in the physics and the L2 kind."""
    generator = random.Random(seed)
    count = generator.randint(0, 14)
    kinds = [generator.choice(KIND_NAMES) for _ in range(count)]
    sources = [sorted({generator.randrange(count) for _ in range(generator.randint(0, 5))}) for _ in range(count)]
    return kinds, sources


@pytest.mark.base
@pytest.mark.parametrize("seed", range(400))
def test_the_evaluation_order_of_a_generated_graph_is_python_s(implementation: Implementation, seed: int) -> None:
    """Kind by kind, the L2 controllers after those they read, every commanded device before what its controller reads."""
    kinds, sources = random_graph(seed)
    expected = Implementation("standin").evaluation_positions(kinds, sources)
    assert implementation.evaluation_positions(kinds, sources) == expected


@pytest.mark.parametrize(
    "kinds, sources, positions, physics_cycles, l2_cycles",
    [
        # The docstring examples of hisim/evaluation_order.py and Simulator.evaluation_order_of.
        (["PhysicsComponent", "PhysicsComponent", "L1ControllerComponent"], [[1], [2], [0]], [2, 1, 0], [], []),
        (["L2ControllerComponent", "L2ControllerComponent", "L2ControllerComponent"], [[1], [2], [1]], [1, 2, 0], [], [[1, 2]]),
        # Two physics components a controller pairs in both directions form a cycle and keep the order added.
        (
            ["PhysicsComponent", "PhysicsComponent", "L1ControllerComponent", "L1ControllerComponent"],
            [[2], [3], [1], [0]],
            [2, 3, 0, 1],
            [[0, 1]],
            [],
        ),
        # A component that reads itself orders nothing.
        (["PhysicsComponent", "L2ControllerComponent"], [[0], [1]], [1, 0], [], []),
        ([], [], [], [], []),
    ],
)
@pytest.mark.base
def test_the_evaluation_order_of_a_known_graph(
    implementation: Implementation,
    kinds: List[str],
    sources: List[List[int]],
    positions: List[int],
    physics_cycles: List[List[int]],
    l2_cycles: List[List[int]],
) -> None:
    """Graphs whose order and cycles are worked out by hand, so the oracle itself is checked."""
    assert Implementation("standin").evaluation_positions(kinds, sources) == (positions, physics_cycles, l2_cycles)
    assert implementation.evaluation_positions(kinds, sources) == (positions, physics_cycles, l2_cycles)


# --- slots, sources and limits of hand-made wired systems ------------------------------------------------------------


def component(
    name: str, kind: str, outputs: Sequence[Tuple[str, Optional[str]]], inputs: Sequence[Tuple[str, Optional[Tuple[str, str]]]], class_name: str = ""
) -> Dict[str, Any]:
    """One component of a hand-made wired system."""
    return {
        "name": name,
        "class_name": class_name or name + "Class",
        "kind": kind,
        "outputs": [{"field_name": field, "source_component_class": source_class} for field, source_class in outputs],
        "inputs": [{"field_name": field, "source": None if source is None else {"component": source[0], "output": source[1]}} for field, source in inputs],
    }


@pytest.mark.base
def test_an_output_standing_for_a_component_added_later_gets_no_slot(implementation: Implementation) -> None:
    """A dynamic output whose class no earlier component has keeps slot -1, as does one naming its own class."""
    wired = {
        "seconds_per_timestep": 900,
        "components": [
            component("Ems", "L2ControllerComponent", [("ForBattery", "BatteryClass"), ("ForMeter", "MeterClass"), ("Own", "EmsClass"), ("Plain", None)], []),
            component("Meter", "MeterComponent", [("Total", None), ("ForEms", "EmsClass")], [("Load", ("Ems", "Plain"))]),
            component("Battery", "PhysicsComponent", [("Charge", None)], [("Set", ("Ems", "ForBattery")), ("Free", None)]),
        ],
    }
    plan = implementation.loop_plan(wired)
    assert plan["number_of_values"] == 4
    assert [entry["output_slots"] for entry in plan["components"]] == [[-1, -1, -1, 0], [1, 2], [3]]
    assert [entry["input_sources"] for entry in plan["components"]] == [[], [0], [-1, None]]
    assert plan == wired_system.plan_from_wired_system(wired)


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep", [1, 59, 60, 61, 119, 120, 600, 900, 3600, 86400])
def test_the_pass_limit_follows_the_step_length(implementation: Implementation, seconds_per_timestep: int) -> None:
    """``Simulator.maximum_passes_for_step_length``: 100 per 60 s, rounded up, never fewer than 100."""
    wired = {"seconds_per_timestep": seconds_per_timestep, "components": [component("Source", "DataSourceComponent", [("Value", None)], [])]}
    plan = implementation.loop_plan(wired)
    assert plan["maximum_passes"] == Simulator.maximum_passes_for_step_length(seconds_per_timestep)
    assert plan["convergence_threshold"] == cp.SingleTimeStepValues.CONVERGENCE_THRESHOLD
    assert plan["forced_after_passes"] == Simulator.FORCED_CONVERGENCE_AFTER_PASSES


def random_wired_system(seed: int) -> Dict[str, Any]:
    """A wired system of up to 12 components with dynamic outputs, unconnected inputs and reads of skipped outputs."""
    generator = random.Random(seed)
    count = generator.randint(1, 12)
    classes = [f"Class{generator.randint(0, 5)}" for _ in range(count)]
    entries: List[Dict[str, Any]] = []
    for position in range(count):
        source_classes: List[Optional[str]] = [None, None, None, *classes]
        outputs = [(f"Out{index}", generator.choice(source_classes)) for index in range(generator.randint(0, 4))]
        entries.append(component(f"C{position}", generator.choice(KIND_NAMES), outputs, [], class_name=classes[position]))
    every_output = [(entry["name"], output["field_name"]) for entry in entries for output in entry["outputs"]]
    for entry in entries:
        for index in range(generator.randint(0, 4)):
            source = generator.choice(every_output) if every_output and generator.random() < 0.8 else None
            entry["inputs"].append({"field_name": f"In{index}", "source": None if source is None else {"component": source[0], "output": source[1]}})
    return {"seconds_per_timestep": generator.choice([60, 900, 3600]), "components": entries}


@pytest.mark.base
@pytest.mark.parametrize("seed", range(GENERATED_SYSTEMS))
def test_the_plan_of_a_generated_wired_system(implementation: Implementation, seed: int) -> None:
    """Slots with skipped dynamic outputs, sources, order and cycles of a generated system equal the stand-in's."""
    wired = random_wired_system(seed)
    assert implementation.loop_plan(wired) == wired_system.plan_from_wired_system(wired)


# --- refusals --------------------------------------------------------------------------------------------------------


def refusal_of(implementation: Implementation, wired: Dict[str, Any]) -> str:
    """The message of the ValueError the implementation raises for a wired system."""
    with pytest.raises(ValueError) as raised:
        implementation.loop_plan(wired)
    return str(raised.value)


@pytest.mark.base
def test_an_input_reading_an_output_nobody_has_is_refused(implementation: Implementation) -> None:
    """The setup rule CB-10 refuses such an input before a run; computed from JSON alone it is a ValueError."""
    wired = {"seconds_per_timestep": 60, "components": [component("Heater", "PhysicsComponent", [("Heat", None)], [("Set", ("Controller", "Signal"))])]}
    message = refusal_of(implementation, wired)
    assert "Heater # Set" in message and "Controller # Signal" in message


@pytest.mark.base
@pytest.mark.parametrize("kind", ["Component", "DynamicComponent", "physicscomponent", ""])
def test_a_kind_the_simulator_does_not_evaluate_is_refused(implementation: Implementation, kind: str) -> None:
    """Only the five kinds of ``Simulator.EVALUATION_ORDER_OF_KINDS`` are evaluated (setup rule CB-11)."""
    wired = {"seconds_per_timestep": 60, "components": [component("Odd", kind, [("Value", None)], [])]}
    assert repr(kind) in refusal_of(implementation, wired)


@pytest.mark.base
def test_a_wired_system_missing_a_field_is_refused(implementation: Implementation) -> None:
    """A renamed field of the JSON fails loudly instead of reading as a default."""
    wired: Dict[str, Any] = {"seconds_per_timestep": 60, "components": [component("Source", "DataSourceComponent", [("Value", None)], [])]}
    del wired["components"][0]["outputs"][0]["source_component_class"]
    with pytest.raises((ValueError, KeyError)):
        implementation.loop_plan(wired)
