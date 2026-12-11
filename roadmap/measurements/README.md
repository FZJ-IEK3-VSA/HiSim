# Measurement records

A spec that rests on a measurement states its setup, its numbers and its conclusion itself. This directory holds
only what it takes to repeat that measurement and what cannot be regenerated: the patches of prototypes that exist
nowhere else, the scripts that generate the inputs, run the cases and compute the spec's numbers, the requests and
simulation parameters a generator does not write, and a result table only where it is small and the direct source of
a spec table. An input a committed generator writes again from a file at the base commit (energy-system variants,
RenoVisor translations, parameter files), a table the spec states, a script's printed output that needs no run, and
raw simulation output (result directories, per-step CSVs, logs, caches, figures) are not committed; each README says
how to write them again. `tests/test_committed_paths.py` fails when a committed file cites a record path that does
not exist.

One directory per measurement, named `<YYYY-MM-DD>-<short-name>`, with a `README.md` that says what was measured, on
which commit, how to run it again and which spec cites it. The files are copies of what ran. They are not maintained,
not linted (`pylintrc-critical-only` ignores this directory) and may not run against today's code; the base commit in
each README is the one they ran on.

## Placeholders in the copied scripts

The scripts ran on one machine with absolute paths. Those paths are replaced by these names, which have to be set or
substituted before a script runs again:

| placeholder | what it stood for |
|---|---|
| `WORK_DIR` | the directory the measurement ran in; `WORK_DIR/<name>` is the measurement's own directory, the layout of this record |
| `WORKTREE` | a scratch checkout of the record's base commit, with the record's patch applied where it has one |
| `HISIM_CHECKOUT` | the main checkout of HiSim |
| `python` | the interpreter of HiSim's development environment (`pip install -e .` on the base commit) |
| `HISIM_CACHE` | a HiSim cache directory (`HISIM_CACHE_DIRECTORIES`) |
| `LPG_BINARY_ROOT` | a preinstalled LoadProfileGenerator (`HISIM_LPG_BINARY_ROOT`) |
| `GRAPHVIZ_BIN` | the directory holding graphviz's `dot` |

## Records

| record | cited by |
|---|---|
| `2026-10-17-two-mode-buffer/` | `roadmap/two_mode_buffer_spec.md` |
| `2026-10-21-heat-pump-keymark-benchmark/` | `roadmap/heat_pump_model_rework_spec.md` §1, `tests/test_heat_pump_carnot_cop.py` |
| `2026-10-22-fluid-loops-dry-run/` | `roadmap/fluid_loops_spec.md` §5 |
| `2026-11-03-emitter-prototype/` | `roadmap/emitters_and_room_temperature_spec.md` Appendix A |
| `2026-11-07-er89-pv-raise/` | `roadmap/emitters_and_room_temperature_spec.md` §2 (D10) |
| `2026-11-09-hisim-seams-import-graph/` | `roadmap/hisim_seams_spec.html`, `roadmap/hisim_seams/current_dependency_graph.excalidraw` |
| `2026-11-25-delivered-heat-against-ideal/` | `roadmap/economics_on_energy_ports_spec.md` §7.1 |
| `2026-11-26-heat-pump-buffer-sizing/` | `roadmap/heat_pump_modulation_spec.md` §1, §7.4 |
| `2026-11-26-heat-pump-modulation-prototypes/` | `roadmap/heat_pump_modulation_spec.md` §7 |
| `2026-11-28-heat-pump-dhw-part-load/` | `roadmap/stratified_water_storage_spec.md` §7 (E6) |
| `2026-11-28-renovisor-weather-year/` | `roadmap/stratified_water_storage_spec.md` §7 (E7) |
| `2026-11-28-stratified-solar-94/` | `roadmap/stratified_water_storage_spec.md` §7 (E4) |
| `2026-11-28-stratified-substep/` | `roadmap/stratified_water_storage_spec.md` §7 (E1, E2, E3, E5) |
| `2026-11-30-heat-pump-reachable-supply/` | `roadmap/emitters_and_room_temperature_spec.md` §9 and Appendix A |
| `2026-12-01-emitter-heat-pump-rating-floor/` | `roadmap/emitters_and_room_temperature_spec.md` §4.5, §4.6 |
| `2026-12-10-emitter-design-by-generator/` | `roadmap/emitters_and_room_temperature_spec.md` Appendix B |
