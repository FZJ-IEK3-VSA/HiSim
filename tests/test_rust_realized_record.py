"""A realized record read without Python gives Python's configurations.

Reading it gives the configurations Python builds the components with.

A run without Python starts from a golden setup's realized record and its ``realized.simulation.yaml`` (spec §4.10,
bead 4fhq.71). What reading them gives is stated by the Python reference
:func:`tests.rust_references.realized_record.realized_record_of`: the file's name and setup kind, the run's parameters as
a whole hand-over carries them (without the machine's cache and inputs directories) and every component with its
realized configuration in the hand-over's form and its input items. Every case runs as each implementation:

- ``python``: the reference itself;
- ``rust``: ``hisim_rust_wiring.realized_record`` (``rust/energy_system/python``) over the plain crate
  ``rust/energy_system`` (``src/record.rs``). Skipped when it is not installed, unless ``HISIM_REALIZED_RECORD_REQUIRED``
  is set.

``HISIM_REALIZED_RECORD_IMPLEMENTATIONS`` (comma separated) limits the implementations, as a gate does. The oracle is
checked first: for every golden setup at 900 s and 60 s, the reference's configurations are exactly those of the
components the build constructs, ``json.loads(component.config.to_json())``, the form a whole hand-over carries. A
refusal compares by the exception's class and its catalogue identifier (``EF-..``), from records of the gas-boiler
household made wrong one way each.
"""

import functools
import glob
import importlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import build_energy_system, write_records
from hisim.simulationparameters import SimulationParameters
from tests.rust_references import config_manifest
from tests.rust_references.realized_record import path_roots, realized_record_of, refusal_of

#: The implementations every case runs as.
IMPLEMENTATIONS = tuple(name for name in os.environ.get("HISIM_REALIZED_RECORD_IMPLEMENTATIONS", "python,rust").split(",") if name)
#: Set, the Rust module must be installed: a missing module fails instead of skipping.
REQUIRED_VARIABLE = "HISIM_REALIZED_RECORD_REQUIRED"
#: The Python module of the Rust implementation.
RUST_MODULE = "hisim_rust_wiring"
#: Every golden setup, and the step lengths its record is written at.
GOLDEN_SETUPS = sorted({Path(path).name.split("__")[0] for path in glob.glob("golden_references/*__full_year_900s.json")})
STEP_LENGTHS_IN_SECONDS = (900, 60)
#: The committed config manifest the Rust reader embeds.
CONFIG_MANIFEST = Path(__file__).resolve().parent.parent / "rust" / "energy_system" / "config_manifest.json"
#: The setup whose record the refusal cases change.
REFUSAL_SETUP = "gas_boiler_household"


class Implementation:
    """One implementation of the reading, called with the two texts and the path roots."""

    def __init__(self, name: str) -> None:
        """Bind the implementation by name; the Rust module is imported or the case skipped."""
        self.name = name
        if name == "rust":
            self.module = importlib.import_module(RUST_MODULE) if os.environ.get(REQUIRED_VARIABLE) else pytest.importorskip(RUST_MODULE)

    def read(self, record_text: str, parameters_text: str) -> Dict[str, Any]:
        """The reading of a record, or ``{"refusal": {"class": ..., "error_id": ...}}`` when it is refused."""
        roots = path_roots()
        if self.name == "python":
            try:
                return realized_record_of(record_text, parameters_text, roots)
            except Exception as error:  # pylint: disable=broad-except  # every refusal is compared by its class and id
                return {"refusal": refusal_of(error)}
        try:
            result: Dict[str, Any] = json.loads(self.module.realized_record(record_text, parameters_text, json.dumps(roots)))
            return result
        except ValueError as error:
            return {"refusal": rust_refusal(str(error))}


def rust_refusal(message: str) -> Dict[str, Any]:
    """A Rust refusal's class and catalogue identifier: its message is ``<Class>: <EF-..> at ...`` or ``<Class>: ...``."""
    class_name, _, rest = message.partition(": ")
    match = re.match(r"(EF-[0-9A-Z]+)\b", rest)
    return {"class": class_name, "error_id": match.group(1) if match else None}


@pytest.fixture(name="implementation", params=IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> Implementation:
    """The implementation under test."""
    return Implementation(str(request.param))


@functools.lru_cache(maxsize=None)
def golden_record(setup: str, seconds_per_timestep: int) -> Tuple[str, str, str]:
    """Build a golden setup once and return its realized record, its parameters and its hand-over configurations.

    All three as text; the configurations as JSON, ``{runtime name: {"class": ..., "config": ...}}``.
    """
    results = Path(tempfile.mkdtemp(prefix=f"realized_record_{setup}_"))
    with CalculationScope.open(label=setup, run_directory=str(results)):
        parameters = SimulationParameters.full_year(year=2021, seconds_per_timestep=seconds_per_timestep)
        parameters.result_directory = str(results)
        built = build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None)
        record_path, _, _, parameters_path = write_records(built, str(results))
        handed = {
            wrapper.my_component.component_name: {
                "class": f"{type(wrapper.my_component).__module__}.{type(wrapper.my_component).__qualname__}",
                "config": json.loads(wrapper.my_component.config.to_json()),
            }
            for wrapper in built.simulator.wrapped_components
        }
    return Path(record_path).read_text(encoding="utf-8"), Path(parameters_path).read_text(encoding="utf-8"), json.dumps(handed)


@pytest.mark.system_setups
@pytest.mark.parametrize("step", STEP_LENGTHS_IN_SECONDS)
@pytest.mark.parametrize("setup", GOLDEN_SETUPS)
def test_the_reference_gives_the_configurations_the_components_are_built_with(setup: str, step: int) -> None:
    """The oracle: reading the record gives the configurations the components are built with.

    Without constructing a component, it gives every component's configuration in the form its whole hand-over
    carries, its class and its runtime name, in file order; the record names no machine path.
    """
    record_text, parameters_text, handed_text = golden_record(setup, step)
    handed = json.loads(handed_text)
    reading = realized_record_of(record_text, parameters_text, path_roots())
    assert [component["runtime_name"] for component in reading["components"]] == list(handed)
    for component in reading["components"]:
        assert component["config"] == handed[component["runtime_name"]]["config"], f"{setup}: {component['name']}"
        assert component["class"] == handed[component["runtime_name"]]["class"]
    assert reading["simulation_parameters"]["seconds_per_timestep"] == step
    assert not any(root in record_text for root in path_roots().values()), "a record carries only ${var} paths"


@pytest.mark.system_setups
@pytest.mark.parametrize("step", STEP_LENGTHS_IN_SECONDS)
@pytest.mark.parametrize("setup", GOLDEN_SETUPS)
def test_a_golden_record_is_read_as_python_reads_it(implementation: Implementation, setup: str, step: int) -> None:
    """The reading equals the reference's, field by field."""
    record_text, parameters_text, _ = golden_record(setup, step)
    expected = realized_record_of(record_text, parameters_text, path_roots())
    actual = implementation.read(record_text, parameters_text)
    assert "refusal" not in actual, f"{setup}: refused {actual.get('refusal')}"
    for key in ("name", "setup_kind", "simulation_parameters"):
        assert actual.get(key) == expected[key], f"{setup}: {key}"
    assert len(actual.get("components", [])) == len(expected["components"]), f"{setup}: the number of components"
    for mine, theirs in zip(actual["components"], expected["components"]):
        assert mine == theirs, f"{setup}: component {theirs['name']}"


#: Records of the gas-boiler household made wrong one way each: a pattern of the record, its replacement, and the
#: refusal's class and catalogue identifier as Python's reading gives them.
BROKEN_RECORDS = {
    "a_field_left_to_size": (r"maximal_thermal_power_in_watt: [0-9.]+[^\n]*\n", "maximal_thermal_power_in_watt: AUTO\n"),
    "a_class_that_does_not_exist": (r"class: hisim\.components\.generic_boiler\.GenericBoiler\n", "class: hisim.components.generic_boiler.NoSuchBoiler\n"),
    "a_module_that_does_not_exist": (r"class: hisim\.components\.gas_meter\.GasMeter\n", "class: hisim.components.no_such_module.GasMeter\n"),
    "an_enum_member_the_enum_lacks": (r"energy_carrier: GAS\n", "energy_carrier: NATURAL_GAS\n"),
    "a_path_variable_nobody_registered": (r"source_path: \$\{inputs\}", "source_path: ${nowhere}"),
    "a_text_that_is_no_yaml": (r"components:\n", "components: [\n"),
}


@pytest.mark.system_setups
@pytest.mark.parametrize("case", sorted(BROKEN_RECORDS))
def test_a_broken_record_is_refused_as_python_refuses_it(implementation: Implementation, case: str) -> None:
    """Each broken record is refused with Python's exception class and catalogue identifier."""
    record_text, parameters_text, _ = golden_record(REFUSAL_SETUP, 900)
    pattern, replacement = BROKEN_RECORDS[case]
    broken, replaced = re.subn(pattern, replacement, record_text, count=1)
    assert replaced == 1, f"{case}: the pattern no longer matches the golden record"
    with pytest.raises(Exception) as refused:  # the refusal is the oracle, whatever its class
        realized_record_of(broken, parameters_text, path_roots())
    assert implementation.read(broken, parameters_text) == {"refusal": refusal_of(refused.value)}


@pytest.mark.base
def test_the_committed_config_manifest_is_current() -> None:
    """The manifest the Rust reader embeds is what the configuration classes say today.

    Regenerate it with ``python -m tests.rust_references.config_manifest > rust/energy_system/config_manifest.json``.
    """
    assert CONFIG_MANIFEST.read_text(encoding="utf-8") == config_manifest.render(), f"{CONFIG_MANIFEST} is stale"
