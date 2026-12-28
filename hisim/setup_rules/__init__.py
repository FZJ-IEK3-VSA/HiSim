"""The setup rules: every check of a simulated system, one class per rule, run by one registry at the pipeline's hooks.

A setup rule (``SetupRule``, ``rule.py``) is one named check on one subject at one stage, with a stable code
(``EP-06``), a kebab-case name (``room-heat-needs-receiver``), a docstring in the template "What it checks / Why /
Example of a fault / How to fix", and a pure ``check`` method that returns every fault it finds. The stages
(``RuleStage``) are ``LOAD`` (an energy-system document: as the reader built it, and in a run both
as declared before expansion and again after its imports and groups were expanded), ``BUILD`` (a file's imports during their expansion, its bound, configured and built
documents, and the simulator's components as added and after connection, before the first step) and
``AFTER_RUN`` (the result table, before the post-processing). The subjects of the stages are in
``hisim/component_system.py`` (the components), ``subjects.py`` (the results) and
``hisim/energy_system/rules/subjects.py`` (the document).

Every setup declares its kind (``SetupKind``, ``hisim.contracts.setup_kind``): ``demo``, ``residential``, ``commercial`` or
``plant``. A rule applies to every kind unless its own ``WAIVED_FOR`` names the kind with a reason; there is no
central table of waivers. ``hisim setup-rules waivers`` prints them all, read from the rules.

This package holds the rules of the components, their energy ports and fluid loops, of the results and of the meters
(``CORE_RULES``), ``hisim/energy_system/rules/`` those of an energy-system file (``DOCUMENT_RULES``, and ``ALL_RULES`` for both), one module per rule family. The
registry (``SetupRuleRegistry``, ``registry.py``) runs the rules of the catalogue it is built from. Hooks call it in
the order a calculation meets them:

- the loader on the file as read (``run_load_rules``, called by ``load_energy_system``);
- the expansion of a file's imports: a schema-4 file on the assemblies it found and then on what it could not
  select, bind or order (``hisim/energy_system/rules/assemblies.py``: ``ImportedAssemblies`` and
  ``ExpandedImports``, stage ``BUILD``), a
  schema-3 file only on its recorded sequence (``ExpandedImports``). This runs before the expanded document's
  ``LOAD`` rules, and expanding a schema-4 file's imports may import component classes to resolve a member's
  configuration;
- the declarative build on the declared document before expansion and again on the expanded document
  after its imports and groups were expanded (``LoadedDocument``, stage ``LOAD``), on its entries
  bound to their classes (``BoundDocument``), on its configured and sized entries
  (``ConfiguredDocument``), and on its constructed and wired components before they are connected
  (``BuiltDocument``), the last three in stage ``BUILD``;
- the simulator on its components as added (``AddedSystem``) and after they are connected (``BuiltSystem``), both
  stage ``BUILD``, before the first step;
- the simulator on the run's results (``RunResults``, stage ``AFTER_RUN``), before the post-processing. It reaches
  the rules through the hooks its driver installs (``hooks.py``, ``SimulationHooks``).

The registry refuses a setup that declares no kind, runs every applicable rule of the stage, logs the faults of the
rules that only log, and raises one ``SetupRuleViolation`` with every fault of the enforced rules, in code order,
and every rule it skipped. ``inventory.py`` lists every check HiSim applies, those that live here and those that
stay elsewhere, from the records in ``document_records.py``, ``system_records.py`` and ``gate_records.py``. The package imports no component and writes no file.
"""
