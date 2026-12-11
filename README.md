# Measurement records of `roadmap/economics_on_energy_ports_spec.md`

This tag, `measurements/economics-on-energy-ports`, holds the reproduction material of the measurements that HiSim's
spec `roadmap/economics_on_energy_ports_spec.md` (the economics reads the energy flows the components declare on their
ports) cites: the scripts, patches, inputs and small result tables as they ran. The spec states every setup, number
and conclusion itself; this tag only lets someone repeat a measurement. Raw output (result directories, per-step CSVs,
logs, caches, figures) was never kept.

The tag points to an orphan commit: it holds only these records and is not part of main's history. Its files are
copies of what ran. They are not maintained, not linted and may not run against today's code; the base commit of each
record is the one it ran on. The records moved here unchanged from main's `roadmap/measurements/` at `c7da17b13` (PR
#1360).

## Records

| record | what was measured | base commit | cited in the spec |
|---|---|---|---|
| `2026-11-25-delivered-heat-against-ideal/` | delivered heat against the ideal demand in six full-year runs that were on disk | `b6517fafd`, `c3d1935e2`, main of 2026-11-04 (per run in the record) | §7.1 |

Each record's own `README.md` says what was measured, on which commit, which files are kept, how to write again the
ones that were not, and how to run the measurement again.

## Get it

```bash
git fetch origin tag measurements/economics-on-energy-ports
git show measurements/economics-on-energy-ports:<record>/README.md
git worktree add --detach <directory> measurements/economics-on-energy-ports
# or: git archive measurements/economics-on-energy-ports | tar x -C <directory>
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
| `python` | the interpreter of HiSim's development environment (`pip install -e .` on the base commit) |

## When this tag is deleted

The tag is obsolete once these beads are closed. They are the open beads of the spec's pull requests (§5, §8); the
gaps owned by other epics (hisim-pnw7, hisim-component-physics-4g9.71) are left out.

- hisim-economics-ports-25a0.2: The levelized cost of heat divides by the heat delivered, read from the ports;
  UsefulHeatSources and UsefulHeatKind are gone
- hisim-lcoh-heat-costs-only-9f07: Decide what the levelized cost of heat counts: today it divides the whole
  household's equivalent annual cost, appliance electricity included, by the useful heat
- hisim-economics-ports-25a0.3: The household electricity chart, self-consumption and self-sufficiency come from the
  ports; EnergyFlowRole and DeviceEnergySpecs are gone
- hisim-economics-ports-25a0.4: The bills come from the meters' declared exchanges; MeterOutputContracts and MeterSpec
  are gone
- hisim-economics-ports-25a0.5: The published carrier names follow the merged carrier model: the feed-in is
  electricity's export direction and district heating is DISTRICT_HEAT
- hisim-economics-ports-25a0.6: EnergyCarrier is replaced by EnergyBalanceCarrier and hisim/economics/carriers.py is
  deleted

The pull request that closes the last of them deletes the tag (`git push origin
:refs/tags/measurements/economics-on-energy-ports`) and replaces the spec's citation with "evidence tag
`measurements/economics-on-energy-ports` deleted on <date>; the numbers above are the record".
