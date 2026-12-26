# Measurement records of `roadmap/air_conditioner_spec.md`

This tag, `measurements/air-conditioner`, holds the reproduction material of the measurements that HiSim's spec
`roadmap/air_conditioner_spec.md` (HiSim has one air conditioner, which behaves like a real unit at 60 s and agrees with itself
at longer steps) cites: the scripts, house files and small result tables as they ran. The spec states every setup, number and
conclusion itself; this tag only lets someone repeat a measurement. Raw output (result directories, per-step data, logs,
caches) was never kept.

The tag points to an orphan commit: it holds only these records and is not part of main's history. Its files are copies of what
ran. They are not maintained, not linted and may not run against later code; the base commit of each record is the one it ran on.

## Records

| record | what was measured | base commit | cited in the spec |
|---|---|---|---|
| `2026-12-25-simple-air-conditioner-starts/` | how often the simple air conditioner switched on before and after #1638, at 60 and 900 s | `7966431bf` (main before #1638) | §1 |
| `2026-12-26-air-conditioner-step-length/` | cooling, heat and electricity of two houses at 60, 900 and 3600 s, with minimum power shares of 0.1 to 0.65, with the built and the first aim of the long step; the same for a few days | `ef7bb7522` (#1879) | §4.4, §7, Q2, Q4 |
| `2026-12-26-renovisor-air-conditioner/` | two RenoVisor houses with several kinds of request at 60 and 900 s, before and after the one air conditioner; EU data sheets against their point at 35 °C alone | after: `ef7bb7522` (#1879); before: `b158b29b6` (#1873) | §7, Q3 |

The commits of #1873 and #1879 are reachable with `git fetch origin pull/1873/head pull/1879/head`, also after a squash merge.

Each record's own `README.md` says which files are kept and how to run the measurement again.

## Get it

```bash
git fetch origin tag measurements/air-conditioner
git show measurements/air-conditioner:<record>/README.md
git worktree add --detach <directory> measurements/air-conditioner
# or: git archive measurements/air-conditioner | tar x -C <directory>
```

## Placeholders

The scripts read two environment variables:

| variable | meaning |
|---|---|
| `WORKTREE` | a checkout of the record's base commit |
| `WORK_DIR` | an empty directory for the runs; each run's results are deleted when it is done |

`python` is the interpreter of HiSim's development environment (`pip install -e .` on the base commit). Every run uses the
household profile that HiSim ships, so no LoadProfileGenerator and no key is needed.

## When this tag is deleted

The tag is obsolete once these beads are closed. They are the open questions of the spec (§8), which rest on these figures.

- hisim-air-conditioner-part-load-efficiency-c5r8: The efficiency of an air conditioner follows the power it runs at
- hisim-air-conditioner-long-step-aim-h3v6: Which air temperature does an air conditioner aim at in a long step while it runs
  without stopping?
- hisim-air-conditioner-eu-data-sheets-p8n2: How does HiSim use the part-load points of an EU data sheet for an air conditioner?
- hisim-air-conditioner-step-tolerance-w5j9: How closely must an air conditioner's energies at 900 s and 3600 s agree with
  60 s, and which test asserts it?
- hisim-air-conditioner-room-response-k7d4: May the building publish how far one watt moves the indoor air, although no
  component publishes a slope?

The pull request that closes the last of them deletes the tag (`git push origin :refs/tags/measurements/air-conditioner`) and
replaces the spec's citation with "evidence tag `measurements/air-conditioner` deleted on <date>; the numbers above are the
record".
