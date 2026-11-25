"""The Python half of HiSim's Rust twins: the mixed mode, the trace recorder and the state snapshot.

``roadmap/rust_ideas/renovisor_rust_engine_spec.md`` plans the timestep loop and RenoVisor's components as Rust twins
of the Python master. This package is what the pilot of that plan needs on the Python side, and nothing here is
active unless a run asks for it:

- ``rust_twins: [heat_pump]`` in the simulation parameters (or ``["*"]`` for every installed twin; the environment
  variable ``HISIM_TWINS`` overrides it) runs those components' steps on their Rust twins inside the Python simulator
  (:mod:`hisim.rust_engine.twins`);
- ``HISIM_TRACE_COMPONENTS=MoreAdvancedHeatPumpHPLib`` (and ``HISIM_TRACE_STEPS=first:last``) records every call of
  the named components to ``<result directory>/traces/`` (:mod:`hisim.rust_engine.trace`).

``python -m hisim.rust_engine replay TRACE`` replays a trace on the Python component or a twin;
``python -m hisim.rust_engine diff-traces A B`` names the first call where two traces part.

The simulator calls :func:`prepare_run` once the system is connected and :func:`finish_run` after the last step.
"""

from typing import Any, Dict, List

from hisim import log
from hisim.rust_engine import trace, twins


def prepare_run(simulator: Any) -> List[str]:
    """Attach the switched-on twins and install the trace recorders of a connected simulator.

    The twins are attached first, so a trace of a component in mixed mode records what its twin did.

    Args:
        simulator: The simulator, its components connected.

    Returns:
        One line per attached twin and per trace file, for the log.
    """
    components = [wrapper.my_component for wrapper in simulator.wrapped_components]
    lines = twins.attach_switched_on(components, simulator._simulation_parameters)  # pylint: disable=protected-access

    def header_extra(component: Any) -> Dict[str, Any]:
        spec = twins.spec_for(component)
        extra: Dict[str, Any] = {"implementation": "rust" if getattr(component, "rust_twin", None) is not None else "python"}
        if spec is not None:
            extra["handover"] = spec.handover(component)
        return extra

    paths = trace.install(simulator.wrapped_components, simulator._simulation_parameters.result_directory, header_extra)  # pylint: disable=protected-access
    for path in paths:
        log.information(f"Tracing to {path}")
    return lines + [f"trace {path}" for path in paths]


def finish_run() -> None:
    """Close the trace files of the run."""
    trace.close_all()
