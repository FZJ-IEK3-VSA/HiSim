"""The wires an energy-system file plans to, computed from its constructed system, agree with Python's planner.

A run without Python plans the wires of an energy-system file itself (bead 4fhq.49): every input item becomes
field-level wires, a feed through the aggregator's channels, which grows the aggregator's ports. Python hands what the
planner reads over as JSON, the constructed system (``tests/rust_references/constructed_system.py``). Every case runs as
each implementation:

- ``standin``: :func:`tests.rust_references.constructed_system.plan_from_constructed_system`, the real ``WiringPlanner``
  over proxy components rebuilt from the JSON alone;
- ``rust``: ``hisim_rust_wiring.wiring_plan`` (``rust/python/hisim-rust-wiring``) over the plain crate
  ``rust/hisim-wiring``. Skipped when it is not installed, unless ``HISIM_WIRING_PLAN_REQUIRED`` is set.

``HISIM_WIRING_PLAN_IMPLEMENTATIONS`` (comma separated) limits the implementations, as a gate does, and
``HISIM_WIRING_PLAN_GENERATED`` sets the number of generated systems (default 300). Two oracles:

- the golden setups: every one is built at 900 s and 60 s, its constructed system captured as the planner gets it,
  and each implementation's plan compared with the real planner's wires, written-wire count and created ports, and its
  wired system with the connected simulator's (``tests/rust_references/wired_system.py``);
- generated systems: the constructed systems of five golden setups (``CONSTRUCTED_SYSTEMS``, committed; a system test
  keeps them current) renamed, reordered, reweighted and thinned per seed, planned by the stand-in, which the first
  oracle checks against the real planner. A generated system the planner refuses something of is a plan of a file the
  wiring rules refuse (bead 4fhq.50): there an implementation only has to answer without crashing.
"""

import copy
import importlib
import importlib.util
import json
import os
import random
import string
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from hisim.calculation_scope import CalculationScope
from hisim.energy_system import wiring
from hisim.energy_system.executor import build_energy_system
from hisim.simulationparameters import SimulationParameters
from tests.rust_references import constructed_system
from tests.rust_references.wired_system import wired_system_of
from tests.test_rust_wiring import GOLDEN_SETUPS, STEP_LENGTHS_IN_SECONDS

#: The implementations every case runs as.
IMPLEMENTATIONS = tuple(name for name in os.environ.get("HISIM_WIRING_PLAN_IMPLEMENTATIONS", "standin,rust").split(",") if name)

#: Set, the Rust module must be installed: a missing module fails instead of skipping.
REQUIRED_VARIABLE = "HISIM_WIRING_PLAN_REQUIRED"

#: The Python module of the Rust implementation.
RUST_MODULE = "hisim_rust_wiring"

#: The number of generated systems.
GENERATED_SYSTEMS = int(os.environ.get("HISIM_WIRING_PLAN_GENERATED", "300"))

#: The plan's fields an implementation must give, the refusals aside.
PLAN_KEYS = ("wires", "written_wire_count", "created_ports", "wired_system")

#: The golden setups whose constructed systems the generated ones start from, and the file holding them.
SEED_SETUPS = (
    "automatic_default_connections",
    "dynamic_components",
    "gas_boiler_household",
    "household_district_heating_building_sizer",
    "household_heatpump_car_building_sizer",
)
CONSTRUCTED_SYSTEMS = Path(__file__).parent / "rust_twins" / "constructed_systems.json"


class Implementation:
    """One implementation of the plan, called with the constructed system as a dictionary."""

    def __init__(self, name: str) -> None:
        """Bind the implementation by name; the Rust module is imported or the case skipped."""
        self.name = name
        if name == "rust":
            self.module = importlib.import_module(RUST_MODULE) if os.environ.get(REQUIRED_VARIABLE) else pytest.importorskip(RUST_MODULE)

    def plan(self, constructed: Dict[str, Any]) -> Dict[str, Any]:
        """The plan of a constructed system."""
        if self.name == "standin":
            return constructed_system.plan_from_constructed_system(json.loads(json.dumps(constructed)))
        result: Dict[str, Any] = json.loads(self.module.wiring_plan(json.dumps(constructed)))
        return result


def installed_implementations() -> List[str]:
    """The implementations a case checking all of them runs: a Rust module not installed is left out, unless required."""
    return [name for name in IMPLEMENTATIONS if name != "rust" or os.environ.get(REQUIRED_VARIABLE) or importlib.util.find_spec(RUST_MODULE)]


@pytest.fixture(name="implementation", params=IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> Implementation:
    """The implementation under test."""
    return Implementation(str(request.param))


def assert_same_plan(actual: Dict[str, Any], expected: Dict[str, Any], what: str) -> None:
    """Every field of the plan is equal; a differing wire list or wired system names the first entry that differs."""
    for key in PLAN_KEYS:
        if actual.get(key) == expected[key]:
            continue
        if key in ("wires", "wired_system"):
            mine: List[Any] = actual.get(key) or []
            theirs: List[Any] = expected[key]
            if key == "wired_system":
                mine, theirs = (actual.get(key) or {}).get("components", []), expected[key]["components"]
            first = next((index for index, (a, b) in enumerate(zip(mine, theirs)) if a != b), min(len(mine), len(theirs)))
            raise AssertionError(
                f"{what}: {key} has {len(mine)} entries against {len(theirs)}; the first differing, #{first}: "
                f"{mine[first] if first < len(mine) else None} != {theirs[first] if first < len(theirs) else None}"
            )
        raise AssertionError(f"{what}: {key} is {actual.get(key)!r}, not {expected[key]!r}")


# --- the golden setups -----------------------------------------------------------------------------------------------


def captured_golden(setup: str, seconds_per_timestep: int, directory: Path, monkeypatch: pytest.MonkeyPatch) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Build a golden setup; return its constructed system as the planner got it and the plan Python made of it.

    The plan is the real planner's wires, written-wire count, created ports and refusals, and the wired system of the
    simulator once it connected its inputs.
    """
    captured: Dict[str, Any] = {}
    plan = wiring.WiringPlanner.plan

    def capturing_plan(planner: wiring.WiringPlanner) -> List[wiring.PlannedWire]:
        """Export the constructed system, then plan as Python does."""
        captured["constructed"] = constructed_system.constructed_system_of(planner.model, list(planner.components_by_name.items()), seconds_per_timestep)
        wires = plan(planner)
        captured["plan"] = constructed_system.planned_wires_of(planner, wires)
        return wires

    monkeypatch.setattr(wiring.WiringPlanner, "plan", capturing_plan)
    results = directory / "results"
    with CalculationScope.open(label=setup, run_directory=str(results)):
        parameters = SimulationParameters.full_year(year=2021, seconds_per_timestep=seconds_per_timestep)
        parameters.result_directory = str(results)
        simulator = build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None).simulator
        simulator.connect_all_components()
        captured["plan"]["wired_system"] = wired_system_of(simulator)
    monkeypatch.setattr(wiring.WiringPlanner, "plan", plan)
    return json.loads(json.dumps(captured["constructed"])), captured["plan"]


@pytest.mark.system_setups
@pytest.mark.parametrize("step", STEP_LENGTHS_IN_SECONDS)
@pytest.mark.parametrize("setup", GOLDEN_SETUPS)
def test_the_plan_of_a_golden_setup_is_python_s(setup: str, step: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The plan from the constructed system equals the real planner's, and its wired system the simulator's."""
    constructed, expected = captured_golden(setup, step, tmp_path, monkeypatch)
    assert expected["refusals"] == [], f"{setup}: the golden setup's planner refused {expected['refusals']}"
    for name in installed_implementations():
        assert_same_plan(Implementation(name).plan(constructed), expected, f"{name}: {setup} at {step} s")


@pytest.mark.system_setups
def test_the_committed_constructed_systems_are_current(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The constructed systems the generated cases start from are what the golden setups construct today.

    Regenerate them with ``python -m tests.test_rust_wiring_plan``.
    """
    committed = json.loads(CONSTRUCTED_SYSTEMS.read_text(encoding="utf-8"))
    current = {setup: captured_golden(setup, 900, tmp_path / setup, monkeypatch)[0] for setup in SEED_SETUPS}
    assert committed == current, f"{CONSTRUCTED_SYSTEMS} is stale: regenerate it with python -m tests.test_rust_wiring_plan"


# --- generated systems -----------------------------------------------------------------------------------------------


def seed_systems() -> Dict[str, Dict[str, Any]]:
    """The committed constructed systems, by golden setup."""
    systems: Dict[str, Dict[str, Any]] = json.loads(CONSTRUCTED_SYSTEMS.read_text(encoding="utf-8"))
    return systems


def random_name(generator: random.Random, separator: bool) -> str:
    """A component name: an identifier, or an assembly member's address joined by ``-`` when ``separator``."""
    parts = ["".join(generator.choice(string.ascii_letters) for _ in range(generator.randint(1, 6))) for _ in range(generator.randint(2, 3) if separator else 1)]
    return "-".join(parts)


def generated_system(seed: int) -> Dict[str, Any]:
    """A constructed system made from a committed one: renamed, reordered, reweighted and thinned, as the seed says."""
    generator = random.Random(seed)
    systems = seed_systems()
    system = copy.deepcopy(systems[sorted(systems)[seed % len(systems)]])
    components = system["components"]
    if generator.random() < 0.7:
        renamed = {entry["name"]: f"{random_name(generator, False)}{index}" for index, entry in enumerate(components)}
        for index, entry in enumerate(components):
            entry["runtime_name"] = f"{random_name(generator, generator.random() < 0.3)}{index}" if generator.random() < 0.5 else renamed[entry["name"]]
        for entry in components:
            entry["name"] = renamed[entry["name"]]
            entry["default_feeds"] = {renamed[participant]: declarations for participant, declarations in entry["default_feeds"].items()}
            for item in entry["items"]:
                item["source"] = renamed[item["source"]]
    if generator.random() < 0.5:
        generator.shuffle(components)
    for entry in components:
        if generator.random() < 0.5:
            generator.shuffle(entry["items"])
        entry["items"] = [item for item in entry["items"] if generator.random() > 0.1]
        for item in entry["items"]:
            if item["item_kind"] != "aggregator_feed":
                continue
            # A participant only measured keeps the monitored-only weight; a ranked one gets another rank
            if item["weight"] != 999 and generator.random() < 0.5:
                item["weight"] = generator.randint(1, 6)
            if generator.random() < 0.03:
                item["output"] = None
            if item.get("dispatch") and generator.random() < 0.2:
                item["dispatch"]["target_input"] = None
    return system


def generated_cases() -> List[Tuple[int, Dict[str, Any], Dict[str, Any]]]:
    """Every generated system with the stand-in's plan of it."""
    systems = [(seed, generated_system(seed)) for seed in range(GENERATED_SYSTEMS)]
    return [(seed, system, constructed_system.plan_from_constructed_system(system)) for seed, system in systems]


@pytest.mark.base
def test_a_generated_system_plans_as_python_plans_it(implementation: Implementation) -> None:
    """Every generated system the planner accepts gives the stand-in's plan; one it refuses something of gives an
    answer: a plan or a ValueError, never a crash."""
    cases = generated_cases()
    accepted = [(seed, system, plan) for seed, system, plan in cases if not plan["refusals"]]
    assert len(accepted) >= len(cases) // 3, f"only {len(accepted)} of {len(cases)} generated systems are accepted"
    for seed, system, expected in accepted:
        assert_same_plan(implementation.plan(system), expected, f"generated system {seed}")
    for seed, system, expected in cases:
        if expected["refusals"]:
            try:
                implementation.plan(system)
            except ValueError:
                pass


@pytest.mark.base
def test_the_generated_systems_reach_what_a_plan_does() -> None:
    """The generated systems the planner accepts rename with separators, drop items, derive outputs and record
    dispatch signals, so the case above checks each."""
    accepted = [(system, plan) for _, system, plan in generated_cases() if not plan["refusals"]]
    assert any("-" in entry["runtime_name"] for system, _ in accepted for entry in system["components"])
    assert any(item["item_kind"] == "aggregator_feed" and item["output"] is None for system, _ in accepted for entry in system["components"] for item in entry["items"])
    assert any(port.startswith("DispatchFor") for _, plan in accepted for ports in plan["created_ports"].values() for port in ports)
    assert any(port.startswith("DispatchTo") for _, plan in accepted for ports in plan["created_ports"].values() for port in ports)


@pytest.mark.base
def test_a_constructed_system_missing_a_field_is_refused(implementation: Implementation) -> None:
    """A renamed or missing field of the JSON fails loudly instead of reading as a default."""
    system = copy.deepcopy(seed_systems()["gas_boiler_household"])
    del system["components"][0]["default_feeds"]
    with pytest.raises((ValueError, KeyError)):
        implementation.plan(system)


def refresh_constructed_systems(directory: Path) -> None:
    """Rewrite the committed constructed systems from the golden setups as they construct today."""
    monkeypatch = pytest.MonkeyPatch()
    try:
        systems = {setup: captured_golden(setup, 900, directory / setup, monkeypatch)[0] for setup in SEED_SETUPS}
    finally:
        monkeypatch.undo()
    CONSTRUCTED_SYSTEMS.write_text(json.dumps(systems, indent=1, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as temporary:
        refresh_constructed_systems(Path(temporary))
