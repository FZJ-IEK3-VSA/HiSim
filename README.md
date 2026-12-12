# Measurement records of `roadmap/heat_pump_model_rework_spec.md`

This tag, `measurements/heat-pump-model-rework`, holds the reproduction material of the measurements that HiSim's spec
`roadmap/heat_pump_model_rework_spec.md` (the heat pump model gets a Carnot-efficiency COP, a part-load penalty,
defrosting and a sourced capacity law) cites: the scripts, patches, inputs and small result tables as they ran. The
spec states every setup, number and conclusion itself; this tag only lets someone repeat a measurement. Raw output
(result directories, per-step CSVs, logs, caches, figures) was never kept.

The tag points to an orphan commit: it holds only these records and is not part of main's history. Its files are
copies of what ran. They are not maintained, not linted and may not run against today's code; the base commit of each
record is the one it ran on. The keymark record moved here unchanged from main's `roadmap/measurements/` at `c7da17b13`
(PR #1360); the rod-share record was added on 2026-12-12 in a commit whose parent is the tag's earlier commit, so the
earlier content stays reachable.

## Records

| record | what was measured | base commit | cited in the spec |
|---|---|---|---|
| `2026-10-21-heat-pump-keymark-benchmark/` | candidate COP models against the Keymark certificates; defrost formulations over German TRY years | origin/main of 2026-10-21 | §1, decision 2; also `tests/test_heat_pump_carnot_cop.py` |
| `2026-12-12-rod-share-step-length/` | case B's backup-rod share, electricity and delivered heat at 60/300/900/3600 s under three space-heating charge targets (today's +2.5 K end target, +0 K, the midpoint rule) | 8fa917fbb (PR #1374's runs); cc93dc8e0 with the record's patch (the January-week rerun) | §3.1, §5.1, decision 18 |

Each record's own `README.md` says what was measured, on which commit, which files are kept, how to write again the
ones that were not, and how to run the measurement again.

## Get it

```bash
git fetch origin tag measurements/heat-pump-model-rework
git show measurements/heat-pump-model-rework:<record>/README.md
git worktree add --detach <directory> measurements/heat-pump-model-rework
# or: git archive measurements/heat-pump-model-rework | tar x -C <directory>
```

## Run again

1. Check out the record's base commit in a scratch worktree (`WORKTREE`) and apply the record's patch where it
   has one (`2026-12-12-rod-share-step-length/charge_target_strategy.patch`, against cc93dc8e0).
2. Follow the "Run again" section of the record's README, with the placeholders below set.

The keymark record's README was written while it lived in main under `roadmap/measurements/`. Read a path
`roadmap/measurements/<record>/...` in it as `<record>/...` at the root of this tag: a command such as `git apply
"$PWD"/roadmap/measurements/<record>/x.patch` runs from a checkout of this tag with the `roadmap/measurements/` part
dropped. `../<record>/` is the record beside it here, and "the README of roadmap/measurements/" is this README.

## Placeholders in the copied scripts

The scripts ran on one machine with absolute paths. Those paths are replaced by these names, which have to be set or
substituted before a script runs again:

| placeholder | what it stood for |
|---|---|
| `WORK_DIR` | the directory the measurement ran in; `WORK_DIR/<name>` is the measurement's own directory, the layout of the record |
| `python` | the interpreter of HiSim's development environment (`pip install -e .` on the base commit) |

## When this tag is deleted

The tag is obsolete once these beads are closed. They are the open children of the spec's epic
hisim-heat-pump-model-rework-fpqz that are the spec's steps (b), (c) and (d).

- hisim-heat-pump-model-rework-fpqz.3: Air/water heat pumps lose capacity and COP to defrosting around 0-7 °C at high
  humidity, and the reverse-cycle defrost draws heat from the circuit
- hisim-heat-pump-model-rework-fpqz.4: Heat pumps carry a part-load / cycling penalty, so the SCOP calibration factor
  no longer absorbs cycling losses
- hisim-heat-pump-model-rework-fpqz.5: hplib's thermal-power surface is replaced by a sourced capacity law, and HiSim
  no longer depends on hplib

The rod-share record of 2026-12-12 adds no bead: the bead it answers, hisim-rod-share-step-length-67f0, closed with
the decision it records (the spec's decision 18).

The pull request that closes the last of them deletes the tag (`git push origin
:refs/tags/measurements/heat-pump-model-rework`) and replaces the spec's citation with "evidence tag
`measurements/heat-pump-model-rework` deleted on <date>; the numbers above are the record".
