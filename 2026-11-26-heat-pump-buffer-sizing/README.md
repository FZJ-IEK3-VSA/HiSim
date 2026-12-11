# Space-heating buffer size of a heat pump, 2026-11-26

What was measured: the grouped heat-pump twin (`energy_systems/household_heatpump_building_sizer.grouped.energy_system.yaml`,
German single-family house of 1958-68, 7.78 kW heating load, floor heating, variant `metered_directly`) with the buffer
pinned to 10, 20, 35 and 50 l/kW, the whole of 2021 at 900 s and 60 s; side checks with radiators and with the energy
manager and battery. Bead hisim-heat-pump-buffer-plan-7e58. Cited by `roadmap/heat_pump_modulation_spec.md`, whose
§7.4 holds the setup and the table and whose §1 draws the consequence.

Base commit: origin/main `85d1c6b0b`.

## Files

- `make_variants.py <base> <out dir>`: writes the twin as it ran (`base_grouped`, the base file with the variant
  `metered_directly` selected) and its copies with the volume pinned (`buffer_<l/kW>lpkw`: 77.81, 155.62, 272.33 and
  389.04 l), with radiators (`_radiator`, 10, 20, 50 l/kW), with the energy manager and battery (`_ems`, 20 and
  50 l/kW), and the copies of the modulation prototype C (`_c`, record `../2026-11-26-heat-pump-modulation-prototypes/`).
  Checked on 2026-12-11: its output is byte for byte the 14 files the two records held before.
- `params/`: the periods and step lengths, KPIs and CapEx only.
- `run_case.py <energy_system.yaml> <simulation.yaml> <tag>`: one case; keeps the KPIs and twenty columns, deletes
  the result directory. `run.sh <case> <params>` calls it.
- `analyse.py`: writes `results.csv` (and `results.json`, the same rows), the figures of every case.
- `results.csv`: those figures, the source of the spec's §7.4 table.

Not kept: the per-case KPI files, column extracts and logs (`raw/`), the variant files, `results.json`.

## Run again

```bash
git worktree add WORKTREE 85d1c6b0b
git show 85d1c6b0b:energy_systems/household_heatpump_building_sizer.grouped.energy_system.yaml > base.energy_system.yaml
python make_variants.py base.energy_system.yaml yaml
# set the paths (README of roadmap/measurements/), then per case and period:
./run.sh 20lpkw year_900 && ./run.sh 20lpkw year_60   # ... 10lpkw, 35lpkw, 50lpkw, 20lpkw_radiator, 20lpkw_ems, ...
python analyse.py
```
