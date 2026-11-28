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
``python -m hisim.rust_engine diff-traces A B`` names the first call where two traces part; ``HISIM_TRACE_AUDIT=1``
with ``HISIM_TRACE_COMPONENTS=*`` audits every component of a run, and ``passes`` and ``scan`` read such a run's
traces (:mod:`hisim.rust_engine.audit`). ``HISIM_LOOP_CENSUS=1`` records what every component exchanges through the
step values, for the Rust loop (:mod:`hisim.rust_engine.census`). ``HISIM_ENGINE=reference`` runs every time step
through the Python reference of the Rust loop (:mod:`hisim.rust_engine.reference_loop`); ``HISIM_ENGINE=rust`` runs
them on the Rust loop, ``HISIM_ENGINE=rust-standin`` on its Python stand-in (:mod:`hisim.rust_engine.rust_loop`).

The simulator calls :func:`prepare_run` once the system is connected and :func:`finish_run` after the last step.
"""

import os
from typing import Any, Dict, List

from hisim import log
from hisim.rust_engine import census, reference_loop, rust_loop, trace, twins

#: Set (to anything) with ``HISIM_TRACE_COMPONENTS``, the end of the run replays every traced component on its live
#: instance, in order and shuffled (:func:`hisim.rust_engine.audit.audit_live`).
AUDIT_VARIABLE = "HISIM_TRACE_AUDIT"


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

    _RUN["number_of_values"] = len(simulator.all_outputs)
    _RUN["result_directory"] = simulator._simulation_parameters.result_directory  # pylint: disable=protected-access
    plan = reference_loop.install(simulator)
    if plan is not None:
        log.information(f"Every time step runs through the reference loop ({reference_loop.ENGINE_VARIABLE}=reference): "
                        f"{len(plan.components)} components, {plan.number_of_values} values")
    if census.install(simulator.wrapped_components):
        log.information(f"Loop census of {len(simulator.wrapped_components)} components ({census.CENSUS_VARIABLE})")
    paths = trace.install(simulator.wrapped_components, simulator._simulation_parameters.result_directory, header_extra)  # pylint: disable=protected-access
    for path in paths:
        log.information(f"Tracing to {path}")
    # Last, so that the Rust loop sees the attached twins, the trace recorders and the census it gives way to.
    rust_loop.install(simulator)
    return lines + [f"trace {path}" for path in paths]


_RUN: Dict[str, Any] = {}


def finish_run() -> None:
    """Write the loop census when one was taken, audit the traced components when ``HISIM_TRACE_AUDIT`` is set
    (:mod:`hisim.rust_engine.audit`), then close the trace files of the run."""
    census_path = census.write(_RUN["result_directory"]) if "result_directory" in _RUN else None
    if census_path is not None:
        log.information(f"Loop census written to {census_path}")
    if os.environ.get(AUDIT_VARIABLE) and trace._RECORDERS:  # pylint: disable=protected-access
        from hisim.rust_engine import audit  # pylint: disable=import-outside-toplevel

        path = audit.audit_live(trace._RECORDERS, _RUN["number_of_values"], trace._RECORDERS[0].path.parent)  # pylint: disable=protected-access
        log.information(f"Audit of the traced components written to {path}")
    trace.close_all()
