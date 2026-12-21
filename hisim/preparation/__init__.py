"""The preparation phase: the fixed input series of a calculation, computed in one phase before sizing.

A configuration class declares its preparation work in ``PREPARATION_STEPS`` (:class:`hisim.preparation.step.PreparationStep`).
The phase (:class:`hisim.preparation.phase.PreparationPhase`) runs every declared step of a calculation's configurations
in the order of what each step reads, fetches the misses of one kind in one call, and files every result in the
calculation's store (:class:`hisim.preparation.store.PreparedSeriesStore`), where a component looks up its own results
in ``i_prepare_simulation``. The design is ``roadmap/preparation_phase_spec.md`` §4.

Import rule: a module of this package may import numpy, the configuration layer (``hisim.config``), the caches
(``hisim.caching``) and the leaves, but nothing of the component model, the simulator or a component package. The rule
is the group ``preparation`` of ``system_docs/module_graph.yaml``, checked by ``tests/test_module_graph.py``. Reason:
the phase runs before any component exists.

This ``__init__`` imports nothing, so importing one module of the package loads only that module.
"""
