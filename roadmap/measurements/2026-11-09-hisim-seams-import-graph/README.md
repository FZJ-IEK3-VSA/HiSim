# HiSim seams: the measured import graph, 2026-11-09

What was measured: every import statement of `hisim/` (module-level, function-local and try-guarded), the package
graph and its cycles, cross-package imports of private names, `importlib` uses, and the attributes post-processing
reaches through `PostProcessingDataTransfer`. Cited by `roadmap/hisim_seams_spec.html` (§3's per-name counts) and by
the footer of `roadmap/hisim_seams/current_dependency_graph.excalidraw`.

Base commit: origin/main `911498220` (2026-11-09).

## Files

- `import_graph.py <repository root>`: the measurement (standard library only). It writes beside itself
  `modules.json` (every module with its imports), `package_graph.tsv`, `package_edges_detail.tsv`,
  `package_cycles.txt`, `module_cycles.txt`, `private_imports.tsv`, `importlib_uses.tsv`, `lazy_imports.tsv`,
  `top_level.tsv`, `components_cross_imports.tsv` and `summary.json`.
- `dto_accesses.py <repository root>`: what post-processing reaches through the data-transfer object; writes
  `dto_accesses.tsv` beside itself.

Rerunning both on `911498220` reproduces byte for byte the tables this record held before 2026-12-11, so the tables
are not kept. Not kept either: the hand-written tables `component_folders.tsv` (the proposed component folders, which
the spec's folder table states) and `recorded_class_paths.tsv` (a `git grep` count of each class path per directory),
the layer maps' and the drawings' generators (v5 from the import graph, v6 from `system_docs/module_graph.yaml` at
`5c275925e`): the drawings in `roadmap/hisim_seams/` and the SVGs in the spec are their result.

## Run again

```bash
mkdir -p WORK_DIR/repo && git archive 911498220 | tar x -C WORK_DIR/repo
cp roadmap/measurements/2026-11-09-hisim-seams-import-graph/*.py WORK_DIR/
python WORK_DIR/import_graph.py WORK_DIR/repo && python WORK_DIR/dto_accesses.py WORK_DIR/repo
```
