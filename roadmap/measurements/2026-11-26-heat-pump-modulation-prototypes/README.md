# Heat pump modulation: prototypes A and C, 2026-11-26

What was measured: two throwaway prototypes of the heat pump's outlet control against the unpatched code: C, the
chosen design (the device holds its outlet at the set point over the nominal flow, floored at the minimum output),
and A, the rejected one (the buffer's exact end temperature and the exact raising rule). Grouped heat-pump twin,
variant `metered_directly`, floor heating, 7.78 kW, buffers of 20 and 50 l/kW, January and April 2021, 60 s and
900 s; both prototypes set the minimum running and idle times to 600 s. Cited by
`roadmap/heat_pump_modulation_spec.md` §7, which holds the setup and the tables.

Base commit: the spec branch `heat-pump-modulation-spec` at `bad5fa8c2` (code identical to the stratified-storage
spec branch below it).

## Files

- `apply_patch.py` (A), `apply_patch_c.py` (C): apply the prototype to the worktree by text substitution;
  `git checkout -- hisim` reverts it.
- `yaml/`: the twin with 20 and 50 l/kW, and C's copies (`_c`) that set the nominal flow 0.3723 kg/s and the minimum
  output 1945 W.
- `params/`: January and April at 60 s and 900 s.
- `run_case.py`: one case (the buffer-size study's script); `run_set.sh <prefix> [<yaml suffix>]`: the eight cases of
  one variant, two at a time.
- `analyse.py`: writes `results.csv`, every case's figures.

Not kept: the per-case KPI files, column extracts and logs (`raw/`); §7.3 of the spec was computed from the column
extracts.

## Run again

```bash
git worktree add WORKTREE bad5fa8c2
./run_set.sh base                                   # before
python apply_patch.py WORKTREE && ./run_set.sh mod          # prototype A; git -C WORKTREE checkout -- hisim reverts it
python apply_patch_c.py WORKTREE && ./run_set.sh modc _c    # prototype C
python analyse.py
```
