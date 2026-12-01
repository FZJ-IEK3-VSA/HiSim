"""A component's KPI entries, operational and capital costs after a run: the oracle of every Rust ``ComponentKpis``.

A run without Python computes its KPIs in Rust (bead 4fhq.37): every component reports its own entries, opex and
capex from the run's results, as Python's ``Component.component_kpi_entries``, ``get_cost_opex`` and
``capital_cost_data`` do. :func:`capture` runs a golden setup in Python and stops where the post-processing starts,
with every component still holding its state at the end of the run; it writes the run's ``all_outputs`` and results
frame in the form the twins read them, and for every component a twin mirrors what the twin needs to stand in its
place (its whole hand-over, its state, its ``KpiSource``) beside Python's three answers.

``tests/rust_twins/test_kpis.py`` builds each twin from that hand-over, sets that state and compares.
"""

import dataclasses
import json
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import numpy as np

from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import build_energy_system
from hisim.postprocessing import postprocessing_main
from hisim.postprocessing.postprocessing_datatransfer import PostProcessingDataTransfer
from hisim.rust_engine import twins
from hisim.rust_engine.snapshot import StateSnapshot
from hisim.simulationparameters import SimulationParameters


def output_entry(output: Any) -> Dict[str, Any]:
    """One output as ``hisim_postprocessing::OutputColumn`` reads it, each flag qualified by its enum's name."""
    return {
        "component_name": output.component_name,
        "field_name": output.field_name,
        "load_type": output.load_type.name,
        "unit": output.unit.name,
        "postprocessing_flags": [f"{type(flag).__name__}.{flag.name}" for flag in output.postprocessing_flag or []],
    }


def outcome(call: Callable[[], Any]) -> Dict[str, Any]:
    """What a call answers as JSON-ready data, NaN as ``null``: ``{"value": ...}``, or ``{"error": class name}``."""
    try:
        value = call()
    except Exception as error:  # pylint: disable=broad-except
        return {"error": type(error).__name__, "message": str(error)}
    return {"value": json.loads(twins.handover_json(value))}


def entries_of(component: Any, ppdt: PostProcessingDataTransfer) -> List[Dict[str, Any]]:
    """``component_kpi_entries`` as ``KpiEntry.to_dict`` writes each entry."""
    return [entry.to_dict() for entry in component.component_kpi_entries(ppdt.all_outputs, ppdt.results)]


@dataclasses.dataclass(frozen=True)
class ComponentReference:
    """One component a twin mirrors, at the end of its run, and Python's answers."""

    #: The component's runtime name.
    component_name: str
    #: The twin's registered name.
    twin: str
    #: The whole hand-over the twin is built from, as JSON text.
    handover_json: str
    #: The component's state at the end of the run, under the snapshot's dotted paths.
    state: Dict[str, Any]
    #: ``component.kpi_source().to_dict()``, as JSON text.
    source_json: str
    #: ``component_kpi_entries``: the entries, or the error.
    entries: Dict[str, Any]
    #: ``get_cost_opex``, as ``dataclasses.asdict`` with members as their values, or the error.
    opex: Dict[str, Any]
    #: ``capital_cost_data``, likewise.
    capex: Dict[str, Any]


def cost_entry(cost: Any) -> Dict[str, Any]:
    """A cost data class as ``dataclasses.asdict`` lays it out, its load type and tag as their members' values."""
    entry = dataclasses.asdict(cost)
    for key in ("loadtype", "kpi_tag"):
        if entry.get(key) is not None:
            entry[key] = entry[key].value
    return entry


def reference_of(component: Any, ppdt: PostProcessingDataTransfer) -> Optional[ComponentReference]:
    """What the oracle keeps of one component: ``None`` for a component no whole twin mirrors."""
    spec = twins.spec_for(component)
    if spec is None or not spec.whole:
        return None
    return ComponentReference(
        component_name=component.component_name,
        twin=spec.name,
        handover_json=twins.handover_json(spec.handover(component)),
        state=StateSnapshot.take(component),
        source_json=json.dumps(component.kpi_source().to_dict()),
        entries=outcome(lambda: entries_of(component, ppdt)),
        opex=outcome(lambda: cost_entry(component.get_cost_opex(all_outputs=ppdt.all_outputs, postprocessing_results=ppdt.results))),
        capex=outcome(lambda: cost_entry(component.capital_cost_data())),
    )


@dataclasses.dataclass(frozen=True)
class RunReference:
    """A run's results in the twins' form, and every mirrored component's reference."""

    #: ``all_outputs`` as JSON text of ``output_entry``s.
    outputs_json: str
    #: The results frame as one column-major float64 block.
    columns: bytes
    #: The number of steps.
    timesteps: int
    #: The mirrored components, in the simulator's order.
    components: List[ComponentReference]


def capture(setup: str, parameters: SimulationParameters) -> RunReference:
    """Run a golden setup in Python and keep what the oracle compares, where the post-processing would start."""
    captured: Dict[str, RunReference] = {}

    def capturing_run(_: Any, ppdt: PostProcessingDataTransfer) -> None:
        frame = np.asfortranarray(ppdt.results.to_numpy(dtype=np.float64))
        references = [reference_of(wrapper.my_component, ppdt) for wrapper in ppdt.wrapped_components]
        captured["run"] = RunReference(
            outputs_json=json.dumps([output_entry(output) for output in ppdt.all_outputs]),
            columns=frame.tobytes(order="F"),
            timesteps=frame.shape[0],
            components=[reference for reference in references if reference is not None],
        )

    run = postprocessing_main.PostProcessor.run
    postprocessing_main.PostProcessor.run = capturing_run  # type: ignore[method-assign,assignment]
    try:
        results = Path(tempfile.mkdtemp(prefix=f"kpis_{setup}_"))
        with CalculationScope.open(label=setup, run_directory=str(results)):
            parameters.result_directory = str(results)
            built = build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None)
            built.simulator.run_all_timesteps()
    finally:
        postprocessing_main.PostProcessor.run = run  # type: ignore[method-assign]
    return captured["run"]
