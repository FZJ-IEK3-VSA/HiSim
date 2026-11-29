"""What the wiring rules find in an energy-system file, computed from its constructed system, agrees with Python's rules.

A run without Python refuses a mis-wired file itself (bead 4fhq.50): the wiring rules of the setup rules
(``hisim/setup_rules/wiring.py``) judge the planned wires and what the planner recorded it could not do. Python hands
what they read over as JSON, the constructed system (``tests/rust_references/constructed_system.py``). Every case runs as
each implementation:

- ``standin``: :func:`tests.rust_references.constructed_system.findings_from_constructed_system`, the real planner and the
  real rules over proxy components rebuilt from the JSON alone;
- ``rust``: ``hisim_rust_wiring.wiring_findings`` (``rust/python/hisim-rust-wiring``) over the plain crate
  ``rust/hisim-wiring``. Skipped when it is not installed, unless ``HISIM_WIRING_RULES_REQUIRED`` is set.

``HISIM_WIRING_RULES_IMPLEMENTATIONS`` (comma separated) limits the implementations, as a gate does, and
``HISIM_WIRING_RULES_GENERATED`` sets the number of generated systems (default 300). Three oracles:

- the golden setups: every one is built, its constructed system captured as the planner gets it, and each
  implementation's findings compared with what the registry's wiring rules find in the real build;
- broken golden files (``CORPUS``): a golden file changed in one place so that one rule refuses it, built the same
  way; each case names the rule it is written for, which must be among what the real build finds;
- generated systems: the committed constructed systems (``tests/rust_twins/constructed_systems.json``) changed per
  seed in their items and ports, judged by the stand-in, which the two oracles above check against the real build.
"""

import copy
import importlib
import importlib.util
import json
import os
import random
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest
import yaml

from hisim.calculation_scope import CalculationScope
from hisim.energy_system import wiring
from hisim.energy_system.executor import build_energy_system
from hisim.setup_rules.registry import SetupRuleRegistry
from hisim.setup_rules.rule import RuleStage
from hisim.setup_rules.subjects import BuiltDocument
from hisim.simulationparameters import SimulationParameters
from tests.rust_references import constructed_system
from tests.test_rust_wiring import GOLDEN_SETUPS
from tests.test_rust_wiring_plan import seed_systems

#: The implementations every case runs as.
IMPLEMENTATIONS = tuple(name for name in os.environ.get("HISIM_WIRING_RULES_IMPLEMENTATIONS", "standin,rust").split(",") if name)

#: Set, the Rust module must be installed: a missing module fails instead of skipping.
REQUIRED_VARIABLE = "HISIM_WIRING_RULES_REQUIRED"

#: The Python module of the Rust implementation.
RUST_MODULE = "hisim_rust_wiring"

#: The number of generated systems.
GENERATED_SYSTEMS = int(os.environ.get("HISIM_WIRING_RULES_GENERATED", "300"))

#: The step length the files are built at; the wiring does not depend on it.
STEP_IN_SECONDS = 900

#: The rules the generated systems must reach between them, faults or logged.
GENERATED_CODES = ("EF-21", "EF-22", "EF-23", "EF-25", "EF-26", "EF-27", "EF-28", "EF-29", "EF-2A", "EF-2B", "EF-30", "EF-31", "EF-32", "EF-34", "EF-7T")


class Implementation:
    """One implementation of the findings, called with the constructed system as a dictionary."""

    def __init__(self, name: str) -> None:
        """Bind the implementation by name; the Rust module is imported or the case skipped."""
        self.name = name
        if name == "rust":
            self.module = importlib.import_module(RUST_MODULE) if os.environ.get(REQUIRED_VARIABLE) else pytest.importorskip(RUST_MODULE)

    def findings(self, constructed: Dict[str, Any]) -> Dict[str, Any]:
        """The findings of the wiring rules in a constructed system."""
        if self.name == "standin":
            return constructed_system.findings_from_constructed_system(json.loads(json.dumps(constructed)))
        result: Dict[str, Any] = json.loads(self.module.wiring_findings(json.dumps(constructed)))
        return result


def installed_implementations() -> List[str]:
    """The implementations a case checking all of them runs: a Rust module not installed is left out, unless required."""
    return [name for name in IMPLEMENTATIONS if name != "rust" or os.environ.get(REQUIRED_VARIABLE) or importlib.util.find_spec(RUST_MODULE)]


@pytest.fixture(name="implementation", params=IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> Implementation:
    """The implementation under test."""
    return Implementation(str(request.param))


def assert_same_findings(actual: Dict[str, Any], expected: Dict[str, Any], what: str) -> None:
    """The findings are equal; a differing list names its first differing entry."""
    for key in expected:
        if actual.get(key) == expected[key]:
            continue
        mine, theirs = actual.get(key), expected[key]
        if isinstance(mine, list) and isinstance(theirs, list):
            first = next((index for index, (a, b) in enumerate(zip(mine, theirs)) if a != b), min(len(mine), len(theirs)))
            raise AssertionError(
                f"{what}: {key} has {len(mine)} entries against {len(theirs)}; the first differing, #{first}:\n"
                f"{mine[first] if first < len(mine) else None}\n!=\n{theirs[first] if first < len(theirs) else None}"
            )
        raise AssertionError(f"{what}: {key} is\n{mine!r}\nnot\n{theirs!r}")
    extra = sorted(set(actual) - set(expected))
    assert not extra, f"{what}: the findings hold the unexpected fields {extra}"


def codes_of(findings: Dict[str, Any]) -> List[str]:
    """The codes of the faults and the logged faults."""
    return [fault["code"] for fault in [*findings["faults"], *findings["logged"]]]


# --- building a file ----------------------------------------------------------------------------------------------


class ReachedTheWiringRules(Exception):
    """Raised by the capture once the wiring rules' subject is built, so the build stops there."""


def captured_build(path: Path, label: str, directory: Path, monkeypatch: pytest.MonkeyPatch) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Build an energy-system file up to its build rules; return its constructed system and what the wiring rules find.

    Raises:
        Exception: What the build raised before the wiring rules, a refusal of an earlier stage.
    """
    captured: Dict[str, Any] = {}
    plan = wiring.WiringPlanner.plan
    run = SetupRuleRegistry.run

    def capturing_plan(planner: wiring.WiringPlanner) -> List[wiring.PlannedWire]:
        """Export the constructed system of the file's planner, then plan as Python does."""
        captured["constructed"] = constructed_system.constructed_system_of(planner.model, list(planner.components_by_name.items()), STEP_IN_SECONDS)
        monkeypatch.setattr(wiring.WiringPlanner, "plan", plan)
        return plan(planner)

    def capturing_run(registry: SetupRuleRegistry, stage: RuleStage, subject: Any, kind: Any) -> Any:
        """Record what the wiring rules find in the built file, then stop the build."""
        if stage == RuleStage.BUILD and isinstance(subject, BuiltDocument):
            captured["findings"] = constructed_system.wiring_findings_of(subject, kind)
            raise ReachedTheWiringRules()
        return run(registry, stage, subject, kind)

    monkeypatch.setattr(wiring.WiringPlanner, "plan", capturing_plan)
    monkeypatch.setattr(SetupRuleRegistry, "run", capturing_run)
    results = directory / "results"
    try:
        with CalculationScope.open(label=label, run_directory=str(results)):
            parameters = SimulationParameters.full_year(year=2021, seconds_per_timestep=STEP_IN_SECONDS)
            parameters.result_directory = str(results)
            build_energy_system(str(path), parameters, assembly_resolver=None)
    except ReachedTheWiringRules:
        pass
    finally:
        monkeypatch.setattr(wiring.WiringPlanner, "plan", plan)
        monkeypatch.setattr(SetupRuleRegistry, "run", run)
    if "findings" not in captured:
        raise AssertionError(f"{label}: the build passed its build rules without the capture")
    if "constructed" not in captured:
        raise AssertionError(f"{label}: a component was not constructed, so nothing was planned: {codes_of(captured['findings'])}")
    return json.loads(json.dumps(captured["constructed"])), captured["findings"]


@pytest.mark.system_setups
@pytest.mark.parametrize("setup", GOLDEN_SETUPS)
def test_the_findings_of_a_golden_setup_are_python_s(setup: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The findings from the constructed system equal what the wiring rules find in the real build; none refuses."""
    constructed, expected = captured_build(Path(f"energy_systems/{setup}.energy_system.yaml"), setup, tmp_path, monkeypatch)
    assert expected["faults"] == [], f"{setup}: the golden setup's wiring rules refuse it: {expected['violation']}"
    for name in installed_implementations():
        assert_same_findings(Implementation(name).findings(constructed), expected, f"{name}: {setup}")


# --- broken golden files ------------------------------------------------------------------------------------------

#: An input item as the file writes it: a bare name, ``{input, from}`` or a feed ``{from, tags, ...}``.
Item = Any


def components_of(document: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The file's component entries by name."""
    components: Dict[str, Dict[str, Any]] = document["components"]
    return components


def items_where(document: Dict[str, Any], kind: str) -> List[Tuple[str, int]]:
    """``(component, index)`` of every item of a kind: ``bare``, ``wire`` (``{input, from}``), ``feed`` or ``dispatch`` (a feed with a dispatch block)."""
    found = []
    for name, entry in components_of(document).items():
        for index, item in enumerate(entry.get("inputs") or []):
            item_kind = "bare" if isinstance(item, str) else "wire" if "input" in item else "feed"
            if item_kind == kind or (kind == "dispatch" and item_kind == "feed" and item.get("dispatch")):
                found.append((name, index))
    return found


def referenced_outputs(document: Dict[str, Any]) -> List[str]:
    """Every ``component.output`` the file's wires and feeds name, sorted: outputs the components declare."""
    return sorted({item["from"] for entry in components_of(document).values() for item in entry.get("inputs") or [] if isinstance(item, dict) and "." in item["from"]})


def item_at(document: Dict[str, Any], where: Tuple[str, int]) -> Item:
    """The item at ``(component, index)``."""
    return components_of(document)[where[0]]["inputs"][where[1]]


def output_typo(document: Dict[str, Any], generator: random.Random) -> None:
    """A wire names an output with its last letter dropped (``EF-21``)."""
    item = item_at(document, generator.choice(items_where(document, "wire")))
    item["from"] = item["from"][:-1]


def input_typo(document: Dict[str, Any], generator: random.Random) -> None:
    """A wire names an input with its last letter dropped (``EF-22``)."""
    item = item_at(document, generator.choice(items_where(document, "wire")))
    item["input"] = item["input"][:-1]


def feed_output_typo(document: Dict[str, Any], generator: random.Random) -> None:
    """A feed names an output with its last letter dropped (``EF-21``)."""
    item = item_at(document, generator.choice(items_where(document, "feed")))
    item["from"] = item["from"][:-1] if "." in item["from"] else f"{item['from']}.Power"


def bare_without_defaults(document: Dict[str, Any], generator: random.Random) -> None:
    """A component lists another, unrelated one as a bare item (``EF-23``, or what its defaults run into)."""
    names = sorted(components_of(document))
    target = generator.choice(names)
    source = generator.choice([name for name in names if name != target])
    components_of(document)[target].setdefault("inputs", []).append(source)


def feed_twice(document: Dict[str, Any], generator: random.Random) -> None:
    """A feed is written twice (``EF-25``)."""
    name, index = generator.choice(items_where(document, "feed"))
    components_of(document)[name]["inputs"].append(copy.deepcopy(item_at(document, (name, index))))


def wire_twice(document: Dict[str, Any], generator: random.Random) -> None:
    """A component also lists the source of one of its written wires as a bare item, whose defaults wire that input again (``EF-26``)."""
    name, index = generator.choice(items_where(document, "wire"))
    source = item_at(document, (name, index))["from"].split(".")[0]
    if source not in components_of(document)[name]["inputs"]:
        components_of(document)[name]["inputs"].append(source)


def feed_to_a_non_aggregator(document: Dict[str, Any], generator: random.Random) -> None:
    """A feed moves to a component that aggregates nothing (``EF-27``)."""
    name, index = generator.choice(items_where(document, "feed"))
    aggregators = {where[0] for where in items_where(document, "feed")}
    target = generator.choice(sorted(set(components_of(document)) - aggregators - {item_at(document, (name, index))["from"].split(".")[0]}))
    components_of(document)[target].setdefault("inputs", []).append(components_of(document)[name]["inputs"].pop(index))


def feed_retagged(document: Dict[str, Any], generator: random.Random) -> None:
    """A feed carries other flow tags (``EF-28``, or a channel that dispatches otherwise)."""
    item = item_at(document, generator.choice(items_where(document, "feed")))
    item["tags"] = [generator.choice(["HEAT_CONSUMPTION", "GAS_CONSUMPTION_UNCONTROLLED", "ELECTRICITY_PRODUCTION", "WATER_CONSUMPTION", "ELECTRICITY_TARGET"])]


def feed_tag_typo(document: Dict[str, Any], generator: random.Random) -> None:
    """A feed's tag is misspelled (``EF-2A``)."""
    item = item_at(document, generator.choice([where for where in items_where(document, "feed") if item_at(document, where).get("tags")]))
    item["tags"] = [f"{item['tags'][0]}S", *item["tags"][1:]]


def dispatch_dropped(document: Dict[str, Any], generator: random.Random) -> None:
    """A feed on a dispatching channel loses its dispatch block (``EF-29``)."""
    del item_at(document, generator.choice(items_where(document, "dispatch")))["dispatch"]


def monitored_feed_ranked(document: Dict[str, Any], generator: random.Random) -> None:
    """A feed only measured gets a rank (``EF-29``)."""
    item = item_at(document, generator.choice([where for where in items_where(document, "feed") if item_at(document, where).get("weight") == 999]))
    item["weight"] = 3


def signal_claimed_twice(document: Dict[str, Any], generator: random.Random) -> None:
    """A second feed, of an output the aggregator does not read yet, claims a dispatch feed's control signal (``EF-2B``)."""
    name, index = generator.choice(items_where(document, "dispatch"))
    item = copy.deepcopy(item_at(document, (name, index)))
    read = {feed["from"] for feed in components_of(document)[name]["inputs"] if isinstance(feed, dict) and "input" not in feed}
    item["from"] = generator.choice([output for output in referenced_outputs(document) if output not in read and output.split(".")[0] != name])
    components_of(document)[name]["inputs"].append(item)


def feed_from_another_output(document: Dict[str, Any], generator: random.Random) -> None:
    """A feed takes another output the file names (``EF-30`` for a unit or a meter's carrier, or what else it breaks)."""
    item = item_at(document, generator.choice(items_where(document, "feed")))
    item["from"] = generator.choice([output for output in referenced_outputs(document) if output != item["from"]])


def wire_from_another_output(document: Dict[str, Any], generator: random.Random) -> None:
    """A wire takes another output the file names (``EF-30``)."""
    item = item_at(document, generator.choice(items_where(document, "wire")))
    item["from"] = generator.choice([output for output in referenced_outputs(document) if output != item["from"]])


def meter_carrier_changed(document: Dict[str, Any], generator: random.Random) -> None:
    """A gas or fuel meter is configured for another carrier than its sources carry (``EF-30``, the meter's own check)."""
    meters = sorted(name for name, entry in components_of(document).items() if entry["class"].endswith((".GasMeter", ".FuelMeter")))
    entry = components_of(document)[generator.choice(meters)]
    field = "gas_loadtype" if entry["class"].endswith(".GasMeter") else "fuel_loadtype"
    current = (entry.get("config") or {}).get(field)
    carriers = [carrier for carrier in ("GAS", "GREEN_HYDROGEN", "OIL", "DISTRICTHEATING", "PELLETS") if carrier != current]
    entry.setdefault("config", {})[field] = generator.choice(carriers)


def item_dropped(document: Dict[str, Any], generator: random.Random) -> None:
    """An item is left out (``EF-31``, ``EF-34``)."""
    name, index = generator.choice([*items_where(document, "wire"), *items_where(document, "bare")])
    del components_of(document)[name]["inputs"][index]


def aggregator_reads_an_aggregator(document: Dict[str, Any], generator: random.Random) -> None:
    """An aggregator also takes an output of another aggregator that observes a flow it observes (``EF-7T``)."""
    aggregators = sorted({where[0] for where in items_where(document, "feed")})
    reader = generator.choice(aggregators)
    other = generator.choice([name for name in aggregators if name != reader])
    feed = copy.deepcopy(item_at(document, generator.choice([where for where in items_where(document, "feed") if where[0] == reader])))
    observed = [item_at(document, where)["from"] for where in items_where(document, "feed") if where[0] == other]
    components_of(document)[reader]["inputs"].append({**feed, "from": other})
    if observed and generator.random() < 0.5:
        components_of(document)[reader]["inputs"].append({**feed, "from": generator.choice(observed)})


#: The ways a golden file is broken, by name.
MUTATIONS: Dict[str, Callable[[Dict[str, Any], random.Random], None]] = {
    function.__name__: function
    for function in (
        output_typo,
        input_typo,
        feed_output_typo,
        bare_without_defaults,
        feed_twice,
        wire_twice,
        feed_to_a_non_aggregator,
        feed_retagged,
        feed_tag_typo,
        dispatch_dropped,
        monitored_feed_ranked,
        signal_claimed_twice,
        feed_from_another_output,
        wire_from_another_output,
        meter_carrier_changed,
        item_dropped,
        aggregator_reads_an_aggregator,
    )
}

#: The broken golden files: the mutation, the golden setup, the seed, and the rules the case is written for. Chosen
#: from what python -m tests.test_rust_wiring_rules prints: per rule, three files of different setups that reach
#: it with as few other rules as there are; the last three reach the gas and fuel meters' own carrier check.
CORPUS: Tuple[Tuple[str, str, int, str], ...] = (
    ("feed_output_typo", "air_conditioned_house", 0, "EF-21"),
    ("feed_output_typo", "automatic_default_connections", 0, "EF-21"),
    ("feed_output_typo", "basic_household", 0, "EF-21"),
    ("input_typo", "air_conditioned_house", 0, "EF-22"),
    ("input_typo", "automatic_default_connections", 0, "EF-22"),
    ("input_typo", "basic_household", 0, "EF-22"),
    ("bare_without_defaults", "air_conditioned_house", 0, "EF-23"),
    ("bare_without_defaults", "automatic_default_connections", 0, "EF-23"),
    ("bare_without_defaults", "basic_household", 0, "EF-23"),
    ("bare_without_defaults", "basic_household", 1, "EF-25 EF-32"),
    ("bare_without_defaults", "default_connections", 1, "EF-25 EF-32"),
    ("bare_without_defaults", "dynamic_components", 0, "EF-25 EF-32"),
    ("wire_twice", "automatic_default_connections", 0, "EF-26"),
    ("wire_twice", "household_heatpump_building_sizer", 0, "EF-26"),
    ("wire_twice", "household_heatpump_car_building_sizer", 0, "EF-26"),
    ("feed_to_a_non_aggregator", "air_conditioned_house", 0, "EF-27"),
    ("feed_to_a_non_aggregator", "automatic_default_connections", 0, "EF-27"),
    ("feed_to_a_non_aggregator", "basic_household", 0, "EF-27"),
    ("feed_retagged", "air_conditioned_house", 1, "EF-28"),
    ("feed_retagged", "automatic_default_connections", 1, "EF-28"),
    ("feed_retagged", "basic_household", 1, "EF-28"),
    ("monitored_feed_ranked", "air_conditioned_house", 0, "EF-29"),
    ("monitored_feed_ranked", "automatic_default_connections", 0, "EF-29"),
    ("monitored_feed_ranked", "basic_household", 0, "EF-29"),
    ("feed_retagged", "air_conditioned_house", 0, "EF-2A"),
    ("feed_retagged", "automatic_default_connections", 0, "EF-2A"),
    ("feed_retagged", "basic_household", 0, "EF-2A"),
    ("signal_claimed_twice", "dynamic_components", 0, "EF-2B"),
    ("signal_claimed_twice", "household_heatpump_building_sizer", 0, "EF-2B"),
    ("signal_claimed_twice", "household_heatpump_car_building_sizer", 1, "EF-2B"),
    ("feed_from_another_output", "air_conditioned_house", 0, "EF-30"),
    ("wire_from_another_output", "automatic_default_connections", 0, "EF-30"),
    ("feed_from_another_output", "basic_household", 0, "EF-30"),
    ("item_dropped", "default_connections", 0, "EF-31"),
    ("item_dropped", "air_conditioned_house", 0, "EF-31"),
    ("item_dropped", "automatic_default_connections", 0, "EF-31"),
    ("item_dropped", "air_conditioned_house", 1, "EF-34"),
    ("item_dropped", "automatic_default_connections", 1, "EF-34"),
    ("item_dropped", "electrolyzer_with_renewables", 0, "EF-34"),
    ("aggregator_reads_an_aggregator", "household_heatpump_building_sizer", 1, "EF-7T"),
    ("feed_to_a_non_aggregator", "household_heatpump_car_building_sizer", 1, "EF-7T"),
    ("aggregator_reads_an_aggregator", "household_heatpump_solar_thermal_building_sizer", 1, "EF-7T"),
    ("meter_carrier_changed", "dynamic_components", 1, "EF-30"),
    ("meter_carrier_changed", "household_district_heating_building_sizer", 1, "EF-30"),
    ("meter_carrier_changed", "household_oil_building_sizer", 0, "EF-30"),
)


def broken_file(mutation: str, setup: str, seed: int, directory: Path) -> Path:
    """Write the golden file broken by a mutation and a seed; return its path."""
    document = yaml.safe_load(Path(f"energy_systems/{setup}.energy_system.yaml").read_text(encoding="utf-8"))
    MUTATIONS[mutation](document, random.Random(seed))
    path = directory / f"{setup}.energy_system.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return path


@pytest.mark.system_setups
@pytest.mark.parametrize("mutation, setup, seed, codes", CORPUS, ids=[f"{case[0]}-{case[1]}-{case[2]}" for case in CORPUS])
def test_the_findings_of_a_broken_file_are_python_s(mutation: str, setup: str, seed: int, codes: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A broken golden file is found by the rules the case is written for, and every implementation finds what Python finds."""
    constructed, expected = captured_build(broken_file(mutation, setup, seed, tmp_path), f"{mutation}-{setup}-{seed}", tmp_path, monkeypatch)
    missing = sorted(set(codes.split()) - set(codes_of(expected)))
    assert not missing, f"{mutation} of {setup} (seed {seed}) is not found by {missing}: {codes_of(expected)}"
    for name in installed_implementations():
        assert_same_findings(Implementation(name).findings(constructed), expected, f"{name}: {mutation} of {setup} (seed {seed})")


# --- generated systems --------------------------------------------------------------------------------------------


#: A generated item change: given the system, the component, the item's index and the generator, it changes the item.
ItemChange = Callable[[Dict[str, Any], Dict[str, Any], int, random.Random], None]


def output_cut(system: Dict[str, Any], entry: Dict[str, Any], index: int, generator: random.Random) -> None:
    """A wire's or a feed's output loses its last letter; a feed without one names ``Powe``."""
    del system, generator
    item = entry["items"][index]
    item["output"] = (item["output"] or "Power")[:-1]


def input_cut(system: Dict[str, Any], entry: Dict[str, Any], index: int, generator: random.Random) -> None:
    """A wire's input loses its last letter."""
    del system, generator
    entry["items"][index]["input"] = entry["items"][index]["input"][:-1]


def duplicated(system: Dict[str, Any], entry: Dict[str, Any], index: int, generator: random.Random) -> None:
    """The item is written twice."""
    del system, generator
    entry["items"].append(copy.deepcopy(entry["items"][index]))


def resourced(system: Dict[str, Any], entry: Dict[str, Any], index: int, generator: random.Random) -> None:
    """The item takes another component's output, or another component as a bare item."""
    item = entry["items"][index]
    item["source"], output = generator.choice([(other["name"], port["field_name"]) for other in system["components"] for port in other["outputs"]])
    if item["item_kind"] != "default_inputs":
        item["output"] = output


def retagged(system: Dict[str, Any], entry: Dict[str, Any], index: int, generator: random.Random) -> None:
    """A feed carries another flow tag, an unknown one among them."""
    del system
    entry["items"][index]["tags"] = [generator.choice(["HEAT_CONSUMPTION", "ELECTRICITY_PRODUCTION", "ELECTRICITY_TARGET", "BATTERY_TARGET", "ELECTRICITY_CONSUMPTIONS"])]


def reranked(system: Dict[str, Any], entry: Dict[str, Any], index: int, generator: random.Random) -> None:
    """A feed gets another weight, and half the time loses or gains a dispatch block."""
    del system
    item = entry["items"][index]
    item["weight"] = generator.choice([999, 1, 2, 3])
    if generator.random() < 0.5:
        item["dispatch"] = None if item["dispatch"] else {"target_input": generator.choice([None, "Input"]), "tags": []}


def retyped(system: Dict[str, Any], entry: Dict[str, Any], index: int, generator: random.Random) -> None:
    """A feed names another component type, an unknown one among them."""
    del system
    entry["items"][index]["component_type"] = generator.choice([None, "BATTERY", "PV", "HEAT_PUMP", "BATTERYS"])


def signal_copied(system: Dict[str, Any], entry: Dict[str, Any], index: int, generator: random.Random) -> None:
    """Another participant's feed claims the same control signal: its tags, weight and dispatch block."""
    item = copy.deepcopy(entry["items"][index])
    item["source"], item["output"] = generator.choice(
        [(other["name"], port["field_name"]) for other in system["components"] for port in other["outputs"] if other["name"] not in (item["source"], entry["name"])]
    )
    entry["items"].append(item)


def moved(system: Dict[str, Any], entry: Dict[str, Any], index: int, generator: random.Random) -> None:
    """The item moves to another component."""
    target = generator.choice([other for other in system["components"] if other is not entry])
    target["items"].append(entry["items"].pop(index))


def dropped(system: Dict[str, Any], entry: Dict[str, Any], index: int, generator: random.Random) -> None:
    """The item is left out."""
    del system, generator
    del entry["items"][index]


def bare_added(system: Dict[str, Any], entry: Dict[str, Any], index: int, generator: random.Random) -> None:
    """The component lists another one as a bare item."""
    del index
    entry["items"].append({"item_kind": "default_inputs", "source": generator.choice([other["name"] for other in system["components"] if other is not entry])})


def aggregator_read(system: Dict[str, Any], entry: Dict[str, Any], index: int, generator: random.Random) -> None:
    """An aggregator's feed is copied to take an output of another aggregator."""
    others = [other for other in system["components"] if other["aggregator"] and other is not entry and other["outputs"]]
    if others:
        other = generator.choice(others)
        entry["items"].append({**copy.deepcopy(entry["items"][index]), "source": other["name"], "output": generator.choice(other["outputs"])["field_name"]})


#: The item changes, by the item kinds they apply to.
ITEM_CHANGES: Tuple[Tuple[ItemChange, Tuple[str, ...]], ...] = (
    (output_cut, ("explicit_wire", "aggregator_feed")),
    (input_cut, ("explicit_wire",)),
    (duplicated, ("default_inputs", "explicit_wire", "aggregator_feed")),
    (resourced, ("default_inputs", "explicit_wire", "aggregator_feed")),
    (retagged, ("aggregator_feed",)),
    (reranked, ("aggregator_feed",)),
    (retyped, ("aggregator_feed",)),
    (signal_copied, ("aggregator_feed",)),
    (moved, ("default_inputs", "explicit_wire", "aggregator_feed")),
    (dropped, ("default_inputs", "explicit_wire", "aggregator_feed")),
    (bare_added, ("default_inputs", "explicit_wire", "aggregator_feed")),
    (aggregator_read, ("aggregator_feed",)),
)


def generated_items(system: Dict[str, Any], generator: random.Random) -> None:
    """Change one item of a constructed system as a broken file would: a name, a tag, a weight, a dispatch block, a duplicate, a move."""
    change, kinds = generator.choice(ITEM_CHANGES)
    candidates = [(entry, index) for entry in system["components"] for index, item in enumerate(entry["items"]) if item["item_kind"] in kinds]
    if candidates:
        entry, index = generator.choice(candidates)
        change(system, entry, index, generator)


def generated_ports(system: Dict[str, Any], generator: random.Random) -> None:
    """Change one port of a constructed system: its load type or unit, its mandatory flags, a name a feed derives, a meter's carrier."""
    components = system["components"]
    entry = generator.choice(components)
    choice = generator.randrange(4)
    ports = entry["inputs"] if choice < 2 else entry["outputs"]
    if choice == 3 and any(other["carrier_check"] for other in components):
        meter = generator.choice([other for other in components if other["carrier_check"]])
        meter["carrier_check"]["configured"] = generator.choice(["ELECTRICITY", "OIL", "GAS", "DISTRICTHEATING"])
    elif choice == 2 and any(other["aggregator"] for other in components):
        aggregator = generator.choice([other for other in components if other["aggregator"]])
        feeds = [item for item in aggregator["items"] if item["item_kind"] == "aggregator_feed" and item["output"]]
        if feeds:
            feed = generator.choice(feeds)
            name = f"{feed['output']}From{feed['source'].replace('-', '_')}"
            template = (aggregator["inputs"] or [{"load_type": "ANY", "unit": "ANY", "unit_value": "-"}])[0]
            aggregator["inputs"].append({**template, "field_name": name, "mandatory": False, "allow_unconnected_mandatory": False})
    elif ports:
        port = generator.choice(ports)
        if choice == 0:
            port["mandatory"], port["allow_unconnected_mandatory"] = generator.choice([(True, False), (True, True), (False, False)])
        else:
            types = [("ELECTRICITY", "WATT", "W"), ("TEMPERATURE", "CELSIUS", "°C"), ("ANY", "ANY", "-"), ("HEATING", "WATT_HOUR", "Wh")]
            port["load_type"], port["unit"], port["unit_value"] = generator.choice(types)


def generated_system(seed: int) -> Dict[str, Any]:
    """A constructed system made from a committed one: one to three items or ports changed, as the seed says."""
    generator = random.Random(seed)
    systems = seed_systems()
    system = copy.deepcopy(systems[sorted(systems)[seed % len(systems)]])
    for _ in range(generator.randint(1, 3)):
        (generated_items if generator.random() < 0.7 else generated_ports)(system, generator)
    return system


def generated_cases() -> List[Tuple[int, Dict[str, Any], Dict[str, Any]]]:
    """Every generated system with the stand-in's findings in it."""
    systems = [(seed, generated_system(seed)) for seed in range(GENERATED_SYSTEMS)]
    return [(seed, system, constructed_system.findings_from_constructed_system(system)) for seed, system in systems]


@pytest.mark.base
def test_a_generated_system_is_judged_as_python_judges_it(implementation: Implementation) -> None:
    """Every generated system gives the stand-in's findings."""
    for seed, system, expected in generated_cases():
        assert_same_findings(implementation.findings(system), expected, f"generated system {seed}")


@pytest.mark.base
def test_the_generated_systems_reach_every_rule() -> None:
    """The generated systems reach every rule the stand-in can find, so the case above checks each."""
    reached = {code for _, _, findings in generated_cases() for code in codes_of(findings)}
    missing = sorted(set(GENERATED_CODES) - reached)
    assert not missing, f"no generated system reaches {missing}"


@pytest.mark.base
def test_a_constructed_system_missing_a_field_is_refused(implementation: Implementation) -> None:
    """A missing field of the JSON fails loudly instead of reading as a default."""
    for field in ("setup_kind", "name"):
        system = copy.deepcopy(seed_systems()["gas_boiler_household"])
        del system[field]
        with pytest.raises((ValueError, KeyError)):
            implementation.findings(system)
    system = copy.deepcopy(seed_systems()["gas_boiler_household"])
    del next(entry for entry in system["components"] if entry["inputs"])["inputs"][0]["mandatory"]
    with pytest.raises((ValueError, KeyError)):
        implementation.findings(system)


def explore(directory: Path, seeds: int, mutations: List[str]) -> None:
    """Print what the mutations of every golden file are found by, for choosing the corpus."""
    monkeypatch = pytest.MonkeyPatch()
    for mutation in mutations:
        for setup in GOLDEN_SETUPS:
            for seed in range(seeds):
                case = directory / f"{mutation}-{setup}-{seed}"
                case.mkdir(parents=True)
                try:
                    path = broken_file(mutation, setup, seed, case)
                except (IndexError, KeyError, ValueError):
                    continue
                outcome: Optional[str]
                try:
                    _, findings = captured_build(path, case.name, case, monkeypatch)
                    outcome = " ".join(sorted(set(codes_of(findings))))
                except Exception as error:  # pylint: disable=broad-except  # an exploration lists what refused it
                    outcome = f"refused before: {type(error).__name__}"
                print(f"{mutation}\t{setup}\t{seed}\t{outcome}", flush=True)


if __name__ == "__main__":
    import sys
    import tempfile

    with tempfile.TemporaryDirectory() as temporary:
        explore(Path(temporary), int(sys.argv[1]) if len(sys.argv) > 1 else 2, sys.argv[2:] or list(MUTATIONS))
