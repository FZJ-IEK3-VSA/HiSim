# Measurements: assemblies spec (`roadmap/declarative_energy_systems/assemblies_spec.md`)

Reproduction material for the decisions D33–D41 and the amendments of 2026-12-11 (§10.1, §13 step 5), which the spec
states with their numbers. Nothing here is read by HiSim.

| record | what | base commit |
|---|---|---|
| `2026-12-11-translator-switch-plan/` | the measured plan for the RenoVisor translator's switch to assemblies (bead hisim-assemblies-lt0b.24): the translator's 35 write sites, the probe counts per twin, the eight parameter gaps, the expansion blockers, the resolver timing; `PLAN.md` and the scripts that measured it | 197871651 |

Fetch: `git fetch origin tag measurements/assemblies`, then `git show measurements/assemblies:<path>`. Rerun a script with
`PYTHONPATH=<a worktree at 197871651>`; the scripts read the probe set and the composed files of that commit, and their
outputs (several MB) were not kept.

Obsolete when bead hisim-switch-cleanup-a6b0 (the last PR of the switch series) closes: the PR that closes it deletes
this tag and replaces the spec's citation with "evidence tag `measurements/assemblies` deleted on <date>; the numbers
above are the record".
