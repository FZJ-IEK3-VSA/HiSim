# Measurement records of `roadmap/stratified_water_storage_spec.md`

This tag, `measurements/stratified-water-storage`, holds the reproduction material of the measurements that HiSim's
spec `roadmap/stratified_water_storage_spec.md` (the stratified hot-water cylinder, sub-stepped inside the simulation
step) cites: the scripts, patches, inputs and small result tables as they ran. The spec states every setup, number and
conclusion itself; this tag only lets someone repeat a measurement. Raw output (result directories, per-step CSVs,
logs, caches, figures) was never kept.

The tag points to an orphan commit: it holds only these records and is not part of main's history. Its files are
copies of what ran. They are not maintained, not linted and may not run against today's code; the base commit of each
record is the one it ran on. The records moved here unchanged from main's `roadmap/measurements/` at `c7da17b13` (PR
#1360).

## Records

| record | what was measured | base commit | cited in the spec |
|---|---|---|---|
| `2026-11-28-stratified-substep/` | the sub-stepping prototype and its three sub-step rules on the Aachen solar twins | `230636791` with `prototype.diff`; E2 and E3 also on `f7405fae0` | §7, E1, E2, E3, E5 |
| `2026-11-28-stratified-solar-94/` | the stratified cylinder on RenoVisor's six solar-thermal cases (renovisorissues #94) | `f7405fae0` with the prototype of `2026-11-28-stratified-substep/` | §7, E4 |
| `2026-11-28-heat-pump-dhw-part-load/` | the heat pump's hot-water part-load fraction (PR #1299) and the charge-end signal | before `46543c8e1`; after: PR #1299; stratified runs on `f7405fae0` | §7, E6 (D13) |
| `2026-11-28-renovisor-weather-year/` | RenoVisor's Dublin weather year against measured and satellite data | `429cbff09` | §7, E7 (D15) |

Each record's own `README.md` says what was measured, on which commit, which files are kept, how to write again the
ones that were not, and how to run the measurement again.

## Get it

```bash
git fetch origin tag measurements/stratified-water-storage
git show measurements/stratified-water-storage:<record>/README.md
git worktree add --detach <directory> measurements/stratified-water-storage
# or: git archive measurements/stratified-water-storage | tar x -C <directory>
```

## Run again

1. Check out the record's base commit in a scratch worktree (`WORKTREE`) and apply the record's patch where it
   has one.
2. Follow the "Run again" section of the record's README, with the placeholders below set.

The record READMEs were written while the records lived in main under `roadmap/measurements/`. Read a path
`roadmap/measurements/<record>/...` in them as `<record>/...` at the root of this tag: a command such as `git apply
"$PWD"/roadmap/measurements/<record>/x.patch` runs from a checkout of this tag with the `roadmap/measurements/` part
dropped. `../<record>/` is the record beside it here, and "the README of roadmap/measurements/" is this README.

## Placeholders in the copied scripts

The scripts ran on one machine with absolute paths. Those paths are replaced by these names, which have to be set or
substituted before a script runs again:

| placeholder | what it stood for |
|---|---|
| `WORK_DIR` | the directory the measurement ran in; `WORK_DIR/<name>` is the measurement's own directory, the layout of the record |
| `WORKTREE` | a scratch checkout of the record's base commit, with the record's patch applied where it has one |
| `python` | the interpreter of HiSim's development environment (`pip install -e .` on the base commit) |
| `HISIM_CACHE` | a HiSim cache directory (`HISIM_CACHE_DIRECTORIES`) |
| `LPG_BINARY_ROOT` | a preinstalled LoadProfileGenerator (`HISIM_LPG_BINARY_ROOT`) |
| `GRAPHVIZ_BIN` | the directory holding graphviz's `dot` |

## When this tag is deleted

The tag is obsolete once these beads are closed. They are the open beads of the spec's bead table (§9) that carry the
spec's own work; the table's neighbours (solar priority, weather files, the cost question, the stratified buffer, the
mapping report) are left out.

- hisim-hydronics-fxix.1: A stratified water storage of N mixed layers replaces the dt/3600 mixing factor of
  heat_exchanger_is_present=False
- hisim-stratified-cylinder-defaults-1eff: The stratified cylinder's defaults (10 layers, coil heights 1.0-0.5 and
  0.25-0.0, pockets 0.7 and 0.1, lambda_eff 1.0 W/(m K)) are sourced from data sheets or standards before RenoVisor
  relies on them
- hisim-stratified-fractional-heights-9b4e: The stratified cylinder's coil inlets and outlets and sensor pockets sit
  at fractional positions within a layer instead of snapping to layer boundaries, so the layer convergence can be
  remeasured and fewer layers may do
- hisim-stratified-charge-end-signal-5e39: A backup charging the stratified hot-water cylinder above 600 s ends its
  charge inside the step on a signal that rises smoothly with the part-load fraction, not on the upper pocket's end
  temperature

The pull request that closes the last of them deletes the tag (`git push origin
:refs/tags/measurements/stratified-water-storage`) and replaces the spec's citation with "evidence tag
`measurements/stratified-water-storage` deleted on <date>; the numbers above are the record".
