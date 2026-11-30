"""The realized record as a run without Python reads it.

What it reads: the file's components with their realized configurations, and the run's parameters.

A run without Python starts from the realized record (``roadmap/rust_ideas/renovisor_rust_engine_spec.md`` §4.10,
bead 4fhq.71): the energy-system file a run writes back (:mod:`hisim.energy_system.record`), every preset expanded
into a complete ``config`` block, every sized value written as the number it was sized to, nothing ``AUTO``, the
switched-off groups absent; and its ``realized.simulation.yaml``. Reading them is the first step of that run; what
it reads is, as JSON (:func:`realized_record_of`):

- ``name`` and ``setup_kind`` (the kind's value) of the file;
- ``simulation_parameters``: what a whole component's hand-over carries of the run's parameters
  (:func:`hisim.rust_engine.twins.simulation_parameters_of`), without the two entries that describe the machine rather
  than the run, ``cache_directories`` and ``inputs_directory``, which a run is given beside the record;
- ``components``, in file order, each its ``name`` (the file's key), ``runtime_name`` (``ComponentID.key``
  of its configuration's identity, the name the simulator knows it by), ``class`` (the component's dotted class path),
  ``config_class`` (its configuration's) and ``config``: the realized configuration exactly as a whole component's
  hand-over carries it, ``json.loads(config.to_json())``, with every ``${var}`` path expanded against the path roots
  the run is given (:func:`path_roots`); and ``items``, the entry's input items as the constructed system writes them
  (``item.model_dump(mode="json")``, :mod:`tests.rust_references.constructed_system`).

The reference runs Python's own stages on the record, those a run takes before it constructs a component: read,
expand the imports and groups (a record has none left), validate the classes, configure and size (a record sizes
nothing). :func:`realized_record_of` is that reference; the harness ``tests/test_rust_realized_record.py`` checks
that its configurations are the hand-over's of the components the record builds, and that Rust's reading of the
same texts is equal to it.
"""

import json
import tempfile
from pathlib import Path
from typing import Any, Dict, Mapping

from hisim.energy_system.classes import validate_classes
from hisim.energy_system.configure import configure_energy_system
from hisim.energy_system.document import RawDocument
from hisim.energy_system.errors import EnergySystemErrorId, EnergySystemRecordError
from hisim.energy_system.executor import EnergySystemExecutor, SimulationParametersReader
from hisim.energy_system.loader import EnergySystemReader
from hisim.energy_system.path_resolver import PathResolver
from hisim.rust_engine.twins import simulation_parameters_of

#: The entries of a hand-over's simulation parameters that describe the machine, not the run: a run is given them.
MACHINE_PARAMETERS = ("cache_directories", "inputs_directory")


def path_roots() -> Dict[str, str]:
    """The roots this machine expands a record's ``${var}`` paths against: ``inputs``, ``utsp_results``, ``cache``, ``cwd``."""
    return dict(PathResolver.get_default_roots())


def run_parameters_of(parameters: Any) -> Dict[str, Any]:
    """The run's parameters as a whole hand-over carries them, without the machine's two entries."""
    return {key: value for key, value in simulation_parameters_of(parameters).items() if key not in MACHINE_PARAMETERS}


def refuse_what_was_sized(configured: Any) -> None:
    """Refuse a record that left a field to size, as its re-run does (:func:`hisim.energy_system.record.verify_rerun`).

    A record sizes nothing: a field still ``AUTO`` would make a run without Python size it, which is the authored
    file's work (bead 4fhq.36). Python's reader sizes such a field and only the re-run's check refuses it, after the
    build; the reading refuses it at once, with the re-run's error.

    Raises:
        EnergySystemRecordError: ``EF-61`` naming the first component and field that was sized.
    """
    for name, config in configured.configs:
        sized = getattr(config, "sizing_record", ()) or ()
        if sized:
            raise EnergySystemRecordError(
                EnergySystemErrorId.RERUN_NOT_REPRODUCED,
                f"components.{name}.config",
                f"re-running a record sized '{sized[0].field}' of '{name}' instead of taking the value the record states.",
            )


def refusal_of(error: Exception) -> Dict[str, Any]:
    """A refusal as the harness compares it: the exception's class and its catalogue identifier (``EF-..``), if any."""
    error_id = getattr(error, "error_id", None)
    return {"class": type(error).__name__, "error_id": getattr(error_id, "value", error_id)}


def realized_record_of(record_text: str, parameters_text: str, roots: Mapping[str, str]) -> Dict[str, Any]:
    """Read a realized record and its parameters as a run without Python reads them (module docstring), JSON-ready.

    Args:
        record_text: The realized record, the YAML text of ``realized.energy_system.yaml``.
        parameters_text: Its parameters, the YAML text of ``realized.simulation.yaml``.
        roots: The path roots by variable name (:func:`path_roots`).

    Returns:
        The file's name and setup kind, the run's parameters and the components with their realized configurations.

    Raises:
        EnergySystemError: As Python's reader refuses the record, for example a class that does not exist, an enum
            member the field's enum lacks, a path variable nobody registered, or a text that is no YAML mapping; and
            ``EF-61`` for a field still ``AUTO`` (:func:`refuse_what_was_sized`).
    """
    with tempfile.TemporaryDirectory(prefix="realized_record_") as directory:
        record_path = Path(directory) / "realized.energy_system.yaml"
        record_path.write_text(record_text, encoding="utf-8")
        parameters_path = Path(directory) / "realized.simulation.yaml"
        parameters_path.write_text(parameters_text, encoding="utf-8")
        parameters = SimulationParametersReader.read(parameters_path)
        document, origin = RawDocument.read(record_path)
        model = EnergySystemReader.build(document, origin)
        resolver = PathResolver(dict(roots))
        executor = EnergySystemExecutor(model=model, simulation_parameters=parameters, path_resolver=resolver, rerun=True)
        expanded, _, _ = executor.expand()
        bindings = validate_classes(expanded)
        configured = configure_energy_system(expanded, bindings=bindings, path_resolver=resolver)
    refuse_what_was_sized(configured)
    entries = expanded.all_components()
    components = []
    for name, config in configured.configs:
        entry = entries[name]
        binding = bindings[name]
        components.append(
            {
                "name": name,
                "runtime_name": config.component_id.key,
                "class": f"{binding.component_class.__module__}.{binding.component_class.__qualname__}",
                "config_class": f"{type(config).__module__}.{type(config).__qualname__}",
                "config": json.loads(config.to_json()),
                "items": [item.model_dump(mode="json") for item in entry.inputs],
            }
        )
    return {"name": expanded.name, "setup_kind": expanded.setup_kind.value, "simulation_parameters": run_parameters_of(parameters), "components": components}
