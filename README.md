# Measurement records of `roadmap/heat_pump_modulation_spec.md`

This tag, `measurements/heat-pump-modulation`, holds the reproduction material of the measurements that HiSim's spec
`roadmap/heat_pump_modulation_spec.md` (the hplib heat pump holds its outlet at its set point, modulating down to a
sourced minimum output) cites: the scripts, patches, inputs and small result tables as they ran. The spec states every
setup, number and conclusion itself; this tag only lets someone repeat a measurement. Raw output (result directories,
per-step CSVs, logs, caches, figures) was never kept.

The tag points to an orphan commit: it holds only these records and is not part of main's history. Its files are
copies of what ran. They are not maintained, not linted and may not run against today's code; the base commit of each
record is the one it ran on. The records moved here unchanged from main's `roadmap/measurements/` at `c7da17b13` (PR
#1360).

## Records

| record | what was measured | base commit | cited in the spec |
|---|---|---|---|
| `2026-11-26-heat-pump-buffer-sizing/` | the space-heating buffer size of a heat pump, 10 to 50 l/kW, full year at 900 s and 60 s | `85d1c6b0b` | header, §7.4 |
| `2026-11-26-heat-pump-modulation-prototypes/` | prototypes A (rejected) and C (chosen) of the outlet control | branch `heat-pump-modulation-spec` at `bad5fa8c2` | §7 |

Each record's own `README.md` says what was measured, on which commit, which files are kept, how to write again the
ones that were not, and how to run the measurement again.

## Get it

```bash
git fetch origin tag measurements/heat-pump-modulation
git show measurements/heat-pump-modulation:<record>/README.md
git worktree add --detach <directory> measurements/heat-pump-modulation
# or: git archive measurements/heat-pump-modulation | tar x -C <directory>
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
| `LPG_BINARY_ROOT` | a preinstalled LoadProfileGenerator (`HISIM_LPG_BINARY_ROOT`) |
| `GRAPHVIZ_BIN` | the directory holding graphviz's `dot` |

## When this tag is deleted

The tag is obsolete once these beads are closed. They are the open beads of the spec's bead table (§9) that are its
own pull requests or reruns; the rework spec's steps b and d (fpqz.4, fpqz.5) and the beads it calls no prerequisite
are left out.

- hisim-ef6u: Above 600 s a part-loaded device splits its part-load ratio into run time and power: it runs the whole
  step at the ratio's power down to its minimal power and cycles only below it
- hisim-heat-pump-buffer-plan-7e58: Decide whether a RenoVisor heat-pump plan buys a space-heating buffer, and get the
  buffer's price from the data owner
- hisim-heat-pump-model-rework-fpqz.8: The space-heating controller releases the backup rod for a house whose heat
  load exceeds the compressor's capacity, since under design C the rod runs only above the compressor's maximal outlet

The pull request that closes the last of them deletes the tag (`git push origin
:refs/tags/measurements/heat-pump-modulation`) and replaces the spec's citation with "evidence tag
`measurements/heat-pump-modulation` deleted on <date>; the numbers above are the record".
