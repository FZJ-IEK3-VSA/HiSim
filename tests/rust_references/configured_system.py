"""An authored energy-system file configured and sized: the oracle of Rust's configuring (bead 4fhq.36.2) and sizing
(4fhq.36.3, .36.4).

``build_energy_system`` reads an authored file, expands it, binds each entry's class and builder, and configures every
entry (``hisim/energy_system/configure.py``, ``EntryConfigurator``): the preset's configuration, or the class's
defaults under a complete ``config`` block, with the entry's ``config`` overrides decoded and its paths expanded. Every
configuration then goes through the sizing kernel at once (``sizing_bridge.resolve_sizing``), which resolves each field
left ``AUTO`` from the facts the other configurations contribute and the entry's ``sizing_sources``.

:func:`capture` builds a golden setup's file in Python and records that one call: the names, classes and
configurations it was given (before sizing), the sources, and what it gave back (the sized configurations, the
kernel's report, or its failure). A configuration is written as the ``config`` block a record writes for it
(:func:`tests.rust_references.config_manifest.written_preset`: an enum by its member's name, a path in its ``${var}``
spelling, ``AUTO`` for a field left to size, an inline law as its tree), so the oracle holds no machine's paths.
"""

import dataclasses
import json
import tempfile
from typing import Any, Dict, List, Optional

from hisim.calculation_scope import CalculationScope
from hisim.energy_system import configure
from hisim.energy_system.executor import build_energy_system
from hisim.simulationparameters import SimulationParameters
from tests.rust_references.config_manifest import written_preset


@dataclasses.dataclass(frozen=True)
class ConfiguredEntry:
    """One component as the sizing kernel was given it, and as it gave it back."""

    #: The component's name, the entry's key.
    name: str
    #: The configuration class's dotted path.
    config_class: str
    #: The configuration before sizing, as a record's ``config`` block writes it.
    configured: Dict[str, Any]
    #: The configuration after sizing, likewise; ``None`` where the kernel failed.
    sized: Optional[Dict[str, Any]]


@dataclasses.dataclass(frozen=True)
class ConfiguredSystem:
    """One authored file configured and sized."""

    #: The authored file's text.
    file_text: str
    #: Every component in the order the kernel was given them.
    entries: List[ConfiguredEntry]
    #: The bridged ``sizing_sources``: consumer, then fact, then the reference or the list of them.
    sources: Dict[str, Dict[str, Any]]
    #: The kernel's report (``ResolutionReport.to_dict``), its values as JSON.
    report: Dict[str, Any]
    #: ``"<exception class>: <message>"`` of the kernel's failure, ``None`` where it resolved every field.
    failure: Optional[str]


def plain(value: Any) -> Any:
    """A report value as JSON: an enum by its member's name, a tuple as a list, everything else as it is."""
    if hasattr(value, "name") and hasattr(value, "value") and not isinstance(value, (int, float, str)):
        return value.name
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    return value


def class_path(config: Any) -> str:
    """The dotted path of a configuration's class."""
    return f"{type(config).__module__}.{type(config).__qualname__}"


def capture(setup: str, parameters: SimulationParameters) -> ConfiguredSystem:
    """Build a golden setup's authored file in Python and keep the one call of the sizing kernel."""
    path = f"energy_systems/{setup}.energy_system.yaml"
    recorded: Dict[str, Any] = {}
    resolve_sizing = configure.resolve_sizing

    def resolving(configs: Any, sources: Any, names: Any) -> Any:
        before = [written_preset(type(config), config, name) for config, name in zip(configs, names)]
        outcome = resolve_sizing(configs, sources, names)
        after: List[Optional[Dict[str, Any]]] = [None] * len(before)
        if outcome.failure is None:
            after = [written_preset(type(config), config, name) for config, name in zip(outcome.configs, names)]
        recorded.update(
            entries=[
                ConfiguredEntry(name=name, config_class=class_path(config), configured=configured, sized=sized)
                for name, config, configured, sized in zip(names, configs, before, after)
            ],
            sources=json.loads(json.dumps(sources)),
            report=plain(outcome.report.to_dict()),
            failure=None if outcome.failure is None else f"{type(outcome.failure).__name__}: {outcome.failure}",
        )
        return outcome

    configure.resolve_sizing = resolving  # type: ignore[assignment]
    try:
        results_directory = tempfile.mkdtemp(prefix=f"configured_{setup}_")
        with CalculationScope.open(label=setup, run_directory=results_directory):
            parameters.result_directory = results_directory
            build_energy_system(path, parameters, assembly_resolver=None)
    finally:
        configure.resolve_sizing = resolve_sizing  # type: ignore[assignment]
    with open(path, encoding="utf-8") as file:
        file_text = file.read()
    return ConfiguredSystem(file_text=file_text, **recorded)


def configured_json(system: ConfiguredSystem) -> str:
    """What Rust's configuring must answer: every entry's name, configuration class and block before sizing."""
    return json.dumps(
        [{"name": entry.name, "config_class": entry.config_class, "config": entry.configured} for entry in system.entries],
        allow_nan=False,
    )
