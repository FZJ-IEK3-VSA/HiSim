# Space-heating buffer size of a heat pump, 2026-11-26

What was measured: the grouped heat-pump twin (`energy_systems/household_heatpump_building_sizer.grouped.energy_system.yaml`,
German single-family house of 1958-68, 7.78 kW heating load, floor heating, variant `metered_directly`) with the buffer
pinned to 10, 20, 35 and 50 l/kW, the whole of 2021 at 900 s and 60 s; side checks with radiators and with the energy
manager and battery. Bead hisim-heat-pump-buffer-plan-7e58. Cited by `roadmap/heat_pump_modulation_spec.md`, whose
§7.4 holds the setup and the table and whose §1 draws the consequence.

Base commit: origin/main `85d1c6b0b`.

## Files

- `yaml/`: `base_grouped.energy_system.yaml` (the twin as it was) and its copies with the volume pinned
  (`buffer_<l/kW>lpkw`), with radiators (`_radiator`) and with the energy manager and battery (`_ems`).
- `params/`: the periods and step lengths, KPIs and CapEx only.
- `run_case.py <energy_system.yaml> <simulation.yaml> <tag>`: one case; keeps the KPIs and twenty columns, deletes
  the result directory. `run.sh <l/kW> <params>` and `run2.sh` call it.
- `analyse.py`: writes `results.csv` and `results.json`, the tables of every case.

Not kept: the per-case KPI files, column extracts and logs (`raw/`).

## Run again

```bash
git worktree add WORKTREE 85d1c6b0b
# set the paths (README of roadmap/measurements/), then per volume and period:
./run.sh 20 year_900 && ./run.sh 20 year_60   # ... 10, 35, 50
python analyse.py
```
