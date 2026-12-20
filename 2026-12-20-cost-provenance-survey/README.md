# 2026-12-20: survey of cost provenance and cost gaps

What was measured: the state of the cost database, the source registry and the provenance ledger on HiSim main
`8ea7ad664`, and, on one finished RenoVisor run for Ireland, the share of the absolute discounted cash flow whose
inputs cite only the AI placeholder source `src_ai_estimates`.

## Files

| file | what it is |
|---|---|
| `survey.md` | the survey as written on 2026-12-20: counts, the list of ledger breaks, the gap table per country, the measured shares. Unchanged; it names working directories of the machine it was written on, which exist nowhere else |
| `rating_prototype.py` | classifies every entry of a run's `cash_flow_timeline.csv` by the sources of its ledger records in `cost_provenance.json` and sums the absolute discounted best estimates per class and perspective |
| `relevance.py` | lists every component class under `hisim.components` with its `cost_relevance` and whether it has its own `get_cost_facts` |

Not kept: the result directory of the RenoVisor run (the contract's worked mockup `calculation-request.mockup-1.yaml`,
run on 2026-12-11 on a main older than `8ea7ad664`).

## Run again

1. Check out `8ea7ad664` in a scratch worktree (`WORKTREE`) with its Python environment.
2. Counts of the cost database: they are plain counts over `hisim/cost_database/devices_<C>.json` and `sources.json`;
   the spec's §7 states each one and what was counted.
3. Shares: run the mockup request (`python -m hisim.renovisor run`, see `hisim/renovisor/how_to_use.md`) to get a
   result directory `RESULTS` holding `cash_flow_timeline.csv` and `cost_provenance.json`, then

   ```bash
   PYTHONPATH=WORKTREE python rating_prototype.py RESULTS WORKTREE/hisim/cost_database/sources.json
   ```

   A run on `8ea7ad664` was not made; the numbers in the spec are those of the run of 2026-12-11.
4. Cost relevance of the component classes: `PYTHONPATH=WORKTREE python relevance.py`.
