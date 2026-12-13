"""The call recorder: what chosen components do in every call of a run, recorded, replayed and compared.

Nothing here runs unless a run asks for it. ``SimulationParameters.component_trace``
(:class:`~hisim.simulationparameters.ComponentTraceSettings`) names the components, by class or component name, ``*``
for all, and optionally the first and last timestep; set, the simulator installs a :class:`ComponentTrace` once the
system is connected and closes it when its loop ends, also when the loop raises, so a run that fails still leaves
readable traces. Unset, the simulator does not import this package. In a simulation-parameters file::

    component_trace:
      components: [GenericBoiler, HeatDistribution]
      first_timestep: 96
      last_timestep: 191

- every call of those components goes to ``<result directory>/traces/`` (:mod:`hisim.component_trace.trace`,
  :mod:`hisim.component_trace.snapshot`);
- ``python -m hisim.component_trace diff-traces A B`` names the first call where two traces of one component part.

The recordings are the reference a Rust twin of a component is checked against
(``roadmap/rust_ideas/renovisor_rust_engine_spec.md``); the ``replay`` command, the ``HISIM_TRACE_AUDIT`` audit and
the hand-over to the twins live on the engine branch (#1307).
"""

from hisim.component_trace.trace import ComponentTrace

__all__ = ["ComponentTrace"]
