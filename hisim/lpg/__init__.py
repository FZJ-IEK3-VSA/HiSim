"""The LoadProfileGenerator service layer: everything HiSim does with the LPG that is not a component.

Import rule: a module of this package may import pandas, numpy, pylpg, the configuration layer, the run's
infrastructure (``hisim.caching``, the write guard) and the leaves (``hisim.log``, ``hisim.window_offset``), but
nothing of ``hisim.component``, the simulator, the components or ``hisim.renovisor``. The rule is the group ``lpg`` of
``system_docs/module_graph.yaml``, checked by ``tests/test_module_graph.py``. Reason: the preparation phase
(``roadmap/preparation_phase_spec.md``) runs the LPG before any component exists.

This ``__init__`` imports nothing and lists no module, so importing one module of the package loads only that module,
and adding a module does not move the cache key of a producer that imports another one (the car's driving profile
fingerprints this file, :mod:`hisim.components.generic_car_profile`).
"""
