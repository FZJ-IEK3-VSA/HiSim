"""The Python half of HiSim's planned Rust engine: recording what components do, call by call, and replaying it.

``roadmap/rust_ideas/renovisor_rust_engine_spec.md`` plans the timestep loop and RenoVisor's components in Rust, each
checked against its Python component as the reference. The first tool that check needs is a recording of what the
Python component does in every call of a real run, and a replay of that recording on another implementation. This
package holds it, and nothing here is active unless a run asks for it:

- ``HISIM_TRACE_COMPONENTS=GenericBoiler`` (class or component names, comma separated, ``*`` for all) and optionally
  ``HISIM_TRACE_STEPS=first:last`` record every call of those components to ``<result directory>/traces/``
  (:mod:`hisim.rust_engine.trace`, :mod:`hisim.rust_engine.snapshot`);
- ``python -m hisim.rust_engine diff-traces A B`` names the first call where two traces of one component part.

The simulator calls :func:`prepare_run` once the system is connected and :func:`finish_run` after the last step.
"""

from typing import Any, Dict, List

from hisim import log
from hisim.rust_engine import trace


def prepare_run(simulator: Any) -> List[str]:
    """Install the trace recorders of a connected simulator; does nothing when ``HISIM_TRACE_COMPONENTS`` is unset.

    Args:
        simulator: The simulator, its components connected.

    Returns:
        The trace files, one per traced component.
    """

    def header_extra(component: Any) -> Dict[str, Any]:  # pylint: disable=unused-argument
        return {"implementation": "python"}

    paths = trace.install(simulator.wrapped_components, simulator._simulation_parameters.result_directory, header_extra)  # pylint: disable=protected-access
    for path in paths:
        log.information(f"Tracing to {path}")
    return [str(path) for path in paths]


def finish_run() -> None:
    """Close the trace files of the run."""
    trace.close_all()
