# Measurement records of `roadmap/cost_provenance_spec.md`

This tag, `measurements/cost-provenance`, holds the reproduction material of the measurements that HiSim's spec
`roadmap/cost_provenance_spec.md` (every cost input states its evidence, and every published cost value lists the
inputs behind it) cites: the survey text and the scripts as they ran. The spec states every setup, number and
conclusion itself; this tag only lets someone repeat a measurement. Raw output (result directories, logs, caches)
was never kept.

The tag points to an orphan commit: it holds only these records and is not part of main's history. Its files are
copies of what ran. They are not maintained, not linted and may not run against today's code; the base commit of each
record is the one it ran on.

## Records

| record | what was measured | base commit | cited in the spec |
|---|---|---|---|
| `2026-12-20-cost-provenance-survey/` | which cost rows cite which kind of source, where the provenance ledger breaks, and what share of one RenoVisor run's discounted cash flow rests on AI placeholder inputs | main `8ea7ad664`; the run itself was produced on 2026-12-11 on an older main | §1, §7 |

## Get it

```bash
git fetch origin tag measurements/cost-provenance
git show measurements/cost-provenance:2026-12-20-cost-provenance-survey/README.md
git worktree add --detach <directory> measurements/cost-provenance
```

## Obsolescence

The tag is obsolete when both beads below are closed; the pull request that closes the last one deletes the tag and
replaces the spec's citation with "evidence tag `measurements/cost-provenance` deleted on <date>; the numbers above
are the record".

- `hisim-cost-inputs-payload-6pp4`: the input list is published, so the classification the prototype script derives
  from ids and kinds is read from the result documents instead.
- `hisim-cost-data-l07.7`: the July placeholder rows are replaced, so the measured shares describe no shipped data.
