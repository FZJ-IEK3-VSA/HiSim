# Measurement records of `roadmap/two_mode_buffer_spec.md`

This tag, `measurements/two-mode-buffer`, holds the reproduction material of the measurements that HiSim's spec
`roadmap/two_mode_buffer_spec.md` (the space-heating buffer as a two-mode buffer: iterated up to 600 s, start-of-step
above) cites: the scripts, patches, inputs and small result tables as they ran. The spec states every setup, number
and conclusion itself; this tag only lets someone repeat a measurement. Raw output (result directories, per-step CSVs,
logs, caches, figures) was never kept.

The tag points to an orphan commit: it holds only these records and is not part of main's history. Its files are
copies of what ran. They are not maintained, not linted and may not run against today's code; the base commit of each
record is the one it ran on. The records moved here unchanged from main's `roadmap/measurements/` at `c7da17b13` (PR
#1360).

## Records

| record | what was measured | base commit | cited in the spec |
|---|---|---|---|
| `2026-10-17-two-mode-buffer/` | the iterated buffer (M2, M4) against the start-of-step buffer of stage D and main, 60 to 3600 s | M2: `38f755ee` (`origin/sh-buffer-mixed-node`) with the record's patches and `351e4854`; S on `stageD-9-close-out` | header (every number marked measured) |

Each record's own `README.md` says what was measured, on which commit, which files are kept, how to write again the
ones that were not, and how to run the measurement again.

## Get it

```bash
git fetch origin tag measurements/two-mode-buffer
git show measurements/two-mode-buffer:<record>/README.md
git worktree add --detach <directory> measurements/two-mode-buffer
# or: git archive measurements/two-mode-buffer | tar x -C <directory>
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

The tag is obsolete once these beads are closed. They are the one open item of the built spec: Q9, the collector's
circuit, left under hisim-hydronics-fxix.17 (the spec's own beads hisim-dbtf, hisim-ufep and hisim-afde are closed).

- hisim-hydronics-fxix.17: The memoryless part-load rule alternates where the draw takes more than the rise the step
  still needs (electric heater beside space heating)

The pull request that closes the last of them deletes the tag (`git push origin
:refs/tags/measurements/two-mode-buffer`) and replaces the spec's citation with "evidence tag
`measurements/two-mode-buffer` deleted on <date>; the numbers above are the record".
