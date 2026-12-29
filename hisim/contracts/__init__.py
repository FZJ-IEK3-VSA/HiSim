"""The types that cross the seams between HiSim's module groups, as plain data.

A contract is a plain data type or pure helper that one group fills and another reads, so that neither imports the
other: port energies (:mod:`~hisim.contracts.port_energies`), energy-port and fluid-loop declarations
(:mod:`~hisim.contracts.energy_ports`), frozen run records (:mod:`~hisim.contracts.run_record`), frozen
economics inputs (:mod:`~hisim.contracts.economics_input`), KPI structures
and addresses (:mod:`~hisim.contracts.kpi_structure`, :mod:`~hisim.contracts.kpi_address`), setup kinds
(:mod:`~hisim.contracts.setup_kind`), the running time of a compressor
(:mod:`~hisim.contracts.compressor_running_time`), saved chart resolution (:mod:`~hisim.contracts.chartbase`), cost facts, errors,
carriers, uncertainty bands, tariff contracts and resolution protocols, evidence vocabularies, and provenance records
(:mod:`~hisim.contracts.cost_facts`, :mod:`~hisim.contracts.cost_errors`, :mod:`~hisim.contracts.carriers`,
:mod:`~hisim.contracts.uncertainty`, :mod:`~hisim.contracts.tariffs`, :mod:`~hisim.contracts.evidence_vocabulary`,
:mod:`~hisim.contracts.provenance`). Callers import directly from each
submodule; this ``__init__.py`` holds no re-exports. Allowed imports are listed in ``system_docs/module_graph.yaml``.
"""
