# HiSim seams: the measured import graph and the dependency drawings, 2026-11-09 to 2026-11-25

What was measured: every import statement of `hisim/` (module-level, function-local and try-guarded), the package
graph and its cycles, cross-package imports of private names, `importlib` uses, and the attributes post-processing
reaches through `PostProcessingDataTransfer`; from these, the current dependency drawing (v5) and, from
`system_docs/module_graph.yaml`, the proposed one (v6). Cited by `roadmap/hisim_seams_spec.html` (§3's per-name counts,
the drawings) and by the footer of `roadmap/hisim_seams/current_dependency_graph.excalidraw`.

Base commits: the import graph on origin/main `911498220` (2026-11-09), drawing v5 on 2026-11-10; drawing v6 from
`system_docs/module_graph.yaml` at origin/main `5c275925e` (2026-11-25; the file last changed in `48eee86f2`).

## Files

- `import_graph.py <repository root>`: the measurement (standard library only); it writes its tables beside itself.
  Kept here: `package_graph.tsv`, `package_cycles.txt`, `module_cycles.txt`, `private_imports.tsv`,
  `importlib_uses.tsv`, `lazy_imports.tsv`, `top_level.tsv`, `summary.json`, `component_folders.tsv`,
  `components_cross_imports.tsv`, `recorded_class_paths.tsv`.
- `dto_accesses.py`: what post-processing reaches through the data-transfer object; `dto_accesses.tsv` its output.
- `design.py`: the module groups and the allowed graph as designed on 2026-11-09, shared by the drawings.
- `make_layer_maps.py`, `inline_svgs.py`: the two layer maps of the spec and their inlining into the HTML;
  `boxes.json` their box list. `shot_html.py`, `locate.py`: screenshots through Playwright Firefox.
- `drawing_v5/make_dependency_graph.py` (reads `modules.json` and `design.py`) and `drawing_v6/make_dependency_graph.py
  [--decided] [module_graph.yaml]` (imports v5's for the layout), each with its `NOTES.txt`.

Not kept: `modules.json` (717 KB, every module with its imports; `import_graph.py` writes it again on the base
commit), the larger tables `package_edges_detail.tsv`, `test_mapping.*` and `dto_accesses_postprocessing_economics.tsv`,
and the drawings' PNGs; the drawings themselves are in `roadmap/hisim_seams/`.

## Run again

```bash
git worktree add WORKTREE 911498220
python roadmap/measurements/2026-11-09-hisim-seams-import-graph/import_graph.py WORKTREE
python roadmap/measurements/2026-11-09-hisim-seams-import-graph/drawing_v5/make_dependency_graph.py
git show 5c275925e:system_docs/module_graph.yaml > module_graph.yaml
python roadmap/measurements/2026-11-09-hisim-seams-import-graph/drawing_v6/make_dependency_graph.py --decided module_graph.yaml
```
