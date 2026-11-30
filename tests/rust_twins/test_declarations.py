"""Every whole component declares its ports from its configuration, and Rust's declaration is Python's (bead 4fhq.72).

A run of a realized record in Rust (``roadmap/rust_ideas/renovisor_rust_engine_spec.md`` §4.10) has every component
state what Python's constructor declares (``tests/rust_references/declarations.py``). The cases, over the constructed
components of every golden setup at 900 s and 60 s (captured where the wiring planner receives them):

- the oracle is complete: a declaration reproduces the component's entry of the constructed system, and its feed rule
  applied to every participant's declaration gives ``DynamicConnectionResolver.default_feeds_of`` for every target and
  participant (:func:`tests.rust_references.declarations.feeds_from`);
- the declaration follows from the configuration: the component rebuilt from its whole hand-over alone
  (:func:`hisim.rust_engine.standin.component_from_handover`) declares the same;
- Rust's ``feeds_from`` (every twin module carries it) gives Python's feeds for the same declarations;
- each twin's ``Twin.declare(config_json, parameters_json)`` gives Python's declaration. A twin whose crate still
  refuses with ``NotImplementedError`` is skipped, unless ``HISIM_DECLARATIONS_REQUIRED`` names it (comma separated, or
  ``*``), which its conversion's gate sets; ``HISIM_DECLARATIONS_TWINS`` limits the cases to those twins.
"""

import dataclasses
import functools
import importlib
import importlib.util
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from hisim.calculation_scope import CalculationScope
from hisim.energy_system import wiring
from hisim.energy_system.executor import build_energy_system
from hisim.energy_system.feed_resolution import DynamicConnectionResolver
from hisim.rust_engine import standin, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_references import constructed_system, declarations
from tests.test_rust_wiring import GOLDEN_SETUPS, STEP_LENGTHS_IN_SECONDS

#: Twins whose Rust declaration must exist: comma separated names, or ``*``.
REQUIRED_VARIABLE = "HISIM_DECLARATIONS_REQUIRED"
#: Twins the cases are limited to: comma separated names; every twin when unset.
TWINS_VARIABLE = "HISIM_DECLARATIONS_TWINS"


def selected_twins() -> List[str]:
    """The twins the Rust cases cover."""
    names = [name for name in os.environ.get(TWINS_VARIABLE, "").split(",") if name]
    return names or sorted(twins.TWINS)


def required(twin: str) -> bool:
    """Whether the twin's Rust declaration must exist."""
    names = os.environ.get(REQUIRED_VARIABLE, "").split(",")
    return "*" in names or twin in names


@dataclasses.dataclass(frozen=True)
class Snapshot:
    """What a golden setup's components declare, taken where the wiring planner receives them, before any port grows."""

    #: Every component's name in the file, in file order.
    names: Tuple[str, ...]
    #: Every component's declaration (``declarations.declaration_of``), by name.
    declared: Dict[str, Dict[str, Any]]
    #: The part of every component's constructed-system entry a declaration gives, by name.
    entries: Dict[str, Dict[str, Any]]
    #: ``DynamicConnectionResolver.default_feeds_of`` for every target and participant, by their names.
    feeds: Dict[Tuple[str, str], List[Dict[str, Any]]]
    #: The whole components: name, twin, the hand-over's config and simulation parameters, and the declaration of the
    #: component rebuilt from its hand-over alone.
    whole: Tuple[Tuple[str, str, Dict[str, Any], Dict[str, Any], Dict[str, Any]], ...]


def snapshot_of(components: Tuple[Tuple[str, Any], ...]) -> Snapshot:
    """Read everything the cases compare from the constructed components, before the planner changes them.

    A whole component's twin is taken without its repository reads (D20): nothing is published before the components
    prepare, and a declaration never depends on the repository.
    """
    declared = {name: declarations.declaration_of(component) for name, component in components}
    entries = {}
    for name, component in components:
        entry = constructed_system.component_entry(name, component, list(components), [])
        entries[name] = {key: entry[key] for key in declarations.constructed_entry_part(declared[name])}
    feeds = {
        (name, participant_name): [declarations.feed_entry(feed) for feed in DynamicConnectionResolver.default_feeds_of(component, participant)]
        for name, component in components
        for participant_name, participant in components
    }
    whole = []
    for name, component in components:
        spec = twins.spec_for(component)
        if spec is None or not spec.whole:
            continue
        handover = json.loads(twins.handover_json(dataclasses.replace(spec, reads=()).handover(component)))
        rebuilt = standin.component_from_handover(handover)
        whole.append((name, spec.name, handover["config"], handover["simulation_parameters"], declarations.declaration_of(rebuilt)))
    return Snapshot(tuple(name for name, _ in components), declared, entries, feeds, tuple(whole))


@functools.lru_cache(maxsize=None)
def constructed(setup: str, seconds_per_timestep: int) -> Snapshot:
    """The snapshot of a golden setup's components as the wiring planner receives them."""
    captured: Dict[str, Snapshot] = {}
    plan = wiring.WiringPlanner.plan

    def capturing_plan(planner: wiring.WiringPlanner) -> List[wiring.PlannedWire]:
        captured["snapshot"] = snapshot_of(tuple(planner.components_by_name.items()))
        return plan(planner)

    wiring.WiringPlanner.plan = capturing_plan  # type: ignore[method-assign,assignment]
    try:
        results = Path(tempfile.mkdtemp(prefix=f"declarations_{setup}_{seconds_per_timestep}_"))
        with CalculationScope.open(label=setup, run_directory=str(results)):
            parameters = SimulationParameters.full_year(year=2021, seconds_per_timestep=seconds_per_timestep)
            parameters.result_directory = str(results)
            build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None)
    finally:
        wiring.WiringPlanner.plan = plan  # type: ignore[method-assign]
    return captured["snapshot"]


CASES = [(setup, step) for setup in GOLDEN_SETUPS for step in STEP_LENGTHS_IN_SECONDS]


@pytest.mark.system_setups
@pytest.mark.parametrize("setup,step", CASES)
def test_a_declaration_reproduces_the_constructed_entry_and_every_default_feed(setup: str, step: int) -> None:
    """The oracle is complete: the constructed system's entry and ``default_feeds_of`` follow from the declarations."""
    snapshot = constructed(setup, step)
    for name in snapshot.names:
        assert declarations.constructed_entry_part(snapshot.declared[name]) == snapshot.entries[name], name
        for participant_name in snapshot.names:
            got = declarations.feeds_from(snapshot.declared[name], snapshot.declared[participant_name], participant_name == name)
            assert got == snapshot.feeds[(name, participant_name)], f"{name} from {participant_name}"


@pytest.mark.system_setups
@pytest.mark.parametrize("setup,step", CASES)
def test_a_declaration_follows_from_the_configuration_alone(setup: str, step: int) -> None:
    """The component rebuilt from its whole hand-over (configuration, parameters, ports) declares what it declared."""
    snapshot = constructed(setup, step)
    for name, _, _, _, rebuilt in snapshot.whole:
        assert rebuilt == snapshot.declared[name], name


def rust_module(twin: str) -> Any:
    """The twin's Rust module; the case is skipped when it is not built, unless the twin is required."""
    module = twins.TWINS[twin].module
    if importlib.util.find_spec(module) is None and not required(twin):
        pytest.skip(f"{module} is not built")
    return importlib.import_module(module)


@pytest.mark.system_setups
@pytest.mark.parametrize("setup,step", CASES)
def test_rust_feeds_from_gives_python_s_feeds(setup: str, step: int) -> None:
    """Rust's ``feeds_from`` over Python's declarations gives Python's feeds, for every target and participant."""
    module = next((importlib.import_module(spec.module) for spec in twins.TWINS.values() if importlib.util.find_spec(spec.module)), None)
    if module is None:
        pytest.skip("no twin module is built")
    snapshot = constructed(setup, step)
    for name in snapshot.names:
        for participant_name in snapshot.names:
            text = module.feeds_from(json.dumps(snapshot.declared[name]), json.dumps(snapshot.declared[participant_name]), participant_name == name)
            assert json.loads(text) == snapshot.feeds[(name, participant_name)], f"{name} from {participant_name}"


@pytest.mark.system_setups
@pytest.mark.parametrize("twin", selected_twins())
def test_the_rust_declaration_is_python_s(twin: str) -> None:
    """``Twin.declare`` gives every instance's Python declaration in every golden setup that holds the class."""
    module = rust_module(twin)
    instances = 0
    for setup, step in CASES:
        snapshot = constructed(setup, step)
        for name, component_twin, config, parameters, _ in snapshot.whole:
            if component_twin != twin:
                continue
            try:
                text = module.Twin.declare(json.dumps(config), json.dumps(parameters))
            except ValueError as refusal:
                if str(refusal).startswith("NotImplementedError") and not required(twin):
                    pytest.skip(f"{twins.TWINS[twin].module} declares nothing yet")
                raise
            assert json.loads(text) == snapshot.declared[name], f"{setup} at {step} s: {name}"
            instances += 1
    if instances == 0:
        pytest.skip(f"no golden setup holds {twins.TWINS[twin].class_path}")
