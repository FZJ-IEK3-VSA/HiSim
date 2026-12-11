# Measurement records of `roadmap/emitters_and_room_temperature_spec.md`

This tag, `measurements/emitters-and-room-temperature`, holds the reproduction material of the measurements that
HiSim's spec `roadmap/emitters_and_room_temperature_spec.md` (the emitter has a size, the heating curve follows from
it, and a generator that cannot reach the emitters' need is flagged) cites: the scripts, patches, inputs and small
result tables as they ran. The spec states every setup, number and conclusion itself; this tag only lets someone
repeat a measurement. Raw output (result directories, per-step CSVs, logs, caches, figures) was never kept.

The tag points to an orphan commit: it holds only these records and is not part of main's history. Its files are
copies of what ran. They are not maintained, not linted and may not run against today's code; the base commit of each
record is the one it ran on. The records moved here unchanged from main's `roadmap/measurements/` at `c7da17b13` (PR
#1360).

## Records

| record | what was measured | base commit | cited in the spec |
|---|---|---|---|
| `2026-11-03-emitter-prototype/` | the EN 442 emitter law, the P-valve variants and the derived heating curve of a throwaway prototype; 646 runs | `d3a1ddc3c` with `prototype_emitter.patch` | Appendix A |
| `2026-11-07-er89-pv-raise/` | the energy manager's PV raise within a step, options a to e | `d3a1ddc3c` with the emitter prototype and the record's two patches | §2 (D10), §8, §9 |
| `2026-11-30-heat-pump-reachable-supply/` | the air/water heat pump's reachable supply, from the component's own functions | `569e2f018` | §9, Appendix A.4 |
| `2026-12-01-emitter-heat-pump-rating-floor/` | the heat pump's rating point in RenoVisor before and after PR 2 | before `48fe4a23d`; after and final: PR #1315's versions named in the record | §4.5, §4.6 |
| `2026-12-10-emitter-design-by-generator/` | the emitter design point by generator on two twins and three RenoVisor requests | `b8f352d14` with `experiment.patch` | Appendix B |

Each record's own `README.md` says what was measured, on which commit, which files are kept, how to write again the
ones that were not, and how to run the measurement again.

## Get it

```bash
git fetch origin tag measurements/emitters-and-room-temperature
git show measurements/emitters-and-room-temperature:<record>/README.md
git worktree add --detach <directory> measurements/emitters-and-room-temperature
# or: git archive measurements/emitters-and-room-temperature | tar x -C <directory>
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

The tag is obsolete once these beads are closed. They are the open beads of the spec's implementation plan (§6);
hisim-legacy-capex-no-lt-radiator-row-5ccb is left out, the spec calls it independent.

- hisim-emitter-design-point-by-generator-f3c5: The heat generator publishes its design-supply class as a sizing fact
  and the heat-distribution controller sizes its emitters at the design point of their type and generator, so
  radiators under a heat pump are 55/45 degC and under a boiler 70/55 degC
- hisim-renovisor-kept-emitter-design-point-f080: The translator writes the design point of kept emitters explicitly,
  so a gas house's radiators stay 70/55 degC beside a planned heat pump while a heat pump's own or new radiators are
  55/45 degC
- hisim-stated-design-flow-overrides-table-d25b: Does a stated design_flow_temperature_in_celsius override the emitter
  design point table?
- hisim-renovisor-translator-epc.1: Post-MVP: write LOW_TEMPERATURE_RADIATOR as the emitter and price it approximated
- hisim-heat-pump-outlet-limit-2vq7: The heat pump's space-heating supply has a configurable maximal temperature,
  which replaces the backup rod's interim outlet limit
- hisim-component-physics-4g9.130: The heat pump publishes its backup heating rod's share of the space-heating
  electricity, its space-heating hours and its maximal space-heating outlet as KPIs of their own, so RenoVisor's KPI
  (d) is space heating alone
- hisim-component-physics-4g9.136: The air/water heat pump cannot be built for a heating reference temperature below
  -7 degC: hplib refuses the generic machine ('COP too low!'), so a Dutch heat-pump request fails at the heat pump's
  build
- hisim-component-physics-4g9.37: The room thermostat moves out of the building and heat-distribution physics into the
  heat-distribution L1 controller; the building publishes its room temperature and receives heat through an emitter
  law

The pull request that closes the last of them deletes the tag (`git push origin
:refs/tags/measurements/emitters-and-room-temperature`) and replaces the spec's citation with "evidence tag
`measurements/emitters-and-room-temperature` deleted on <date>; the numbers above are the record".
