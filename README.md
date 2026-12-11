# Measurement records of `roadmap/fluid_loops_spec.md`

This tag, `measurements/fluid-loops`, holds the reproduction material of the measurements that HiSim's spec
`roadmap/fluid_loops_spec.md` (every fluid loop has an id, one declared pump owner and a conservation check after the
run) cites: the scripts, patches, inputs and small result tables as they ran. The spec states every setup, number and
conclusion itself; this tag only lets someone repeat a measurement. Raw output (result directories, per-step CSVs,
logs, caches, figures) was never kept.

The tag points to an orphan commit: it holds only these records and is not part of main's history. Its files are
copies of what ran. They are not maintained, not linted and may not run against today's code; the base commit of each
record is the one it ran on. The records moved here unchanged from main's `roadmap/measurements/` at `c7da17b13` (PR
#1360).

## Records

| record | what was measured | base commit | cited in the spec |
|---|---|---|---|
| `2026-10-22-fluid-loops-dry-run/` | the dry run of the mass and energy checks, one January week per recorded family | `635404f30` | §5 |

Each record's own `README.md` says what was measured, on which commit, which files are kept, how to write again the
ones that were not, and how to run the measurement again.

## Get it

```bash
git fetch origin tag measurements/fluid-loops
git show measurements/fluid-loops:<record>/README.md
git worktree add --detach <directory> measurements/fluid-loops
# or: git archive measurements/fluid-loops | tar x -C <directory>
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

## When this tag is deleted

The tag is obsolete once these beads are closed. They are the open stage beads of the spec's epic
hisim-hydraulic-circuits-wci7 (stages 2, 3 and 4 of §4).

- hisim-fluid-loop-post-run-check-vnw7: A post-run check fails a run whose fluid loop loses or gains water at a
  member, or heats a loop the wrong way; the energy check is built beside it, switched off
- hisim-fluid-loop-enums-go-8dtc: The three PositionHotWaterStorageInSystemSetup enums go: the HDS's and the heat
  pump's flow source follow from their pumping flags
- hisim-fluid-loop-energy-check-on-lpv9: The fluid loops' energy check is switched on in every member

The pull request that closes the last of them deletes the tag (`git push origin :refs/tags/measurements/fluid-loops`)
and replaces the spec's citation with "evidence tag `measurements/fluid-loops` deleted on <date>; the numbers above
are the record".
