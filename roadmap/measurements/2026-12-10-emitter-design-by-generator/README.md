# Emitter design point by generator, 2026-12-10

What was measured: what the owner decision of 2026-12-10 (radiators 55/45 °C and low-temperature radiators 45/35 °C
behind a heat pump) changes, on two variants of the heat-pump building-sizer twin (radiators, low-temperature
radiators) and three RenoVisor requests on the mockup's house: (i) a heat-pump house on its own radiators with an
empty package, (ii) a gas house with a heat-pump package keeping its radiators, (iii) the same with new radiators.
Full year at 900 s. Cited by `roadmap/emitters_and_room_temperature_spec.md`, Appendix B, which holds the numbers.

Base commit: origin/main `b8f352d14`, with `experiment.patch`: an 11-line switch in `EmitterDesign.for_type` that
returns the heat-pump column process-wide when `HISIM_EXPERIMENT_EMITTER_GENERATOR=heat_pump` is set ("after").

## Files

- `experiment.patch`: the switch.
- `make_twins.sh <out dir>`: writes the twin variants `twin_rad_before/hp_rad.energy_system.yaml` and
  `twin_ltr_before/hp_ltr.energy_system.yaml` (the same file runs before and after): the heat-pump building-sizer
  twin of `b8f352d14`, renamed, with `heating_system: RADIATOR` or `LOW_TEMPERATURE_RADIATOR` on the heat
  distribution controller. Checked on 2026-12-11: byte for byte the files this record held.
  `full_year_900s_kpis_only.simulation.yaml`: their parameters.
- `requests/`: the three RenoVisor requests.
- `run_twin.sh <dir> <yaml> <before|after>`, `run_reno.sh <case> <before|after>`: the runs.
- `extract.py`: every measured quantity of every run into `measurements.json`; `derived.py`: the design-day supply,
  design flow and size-equivalent ratings before and after.

Not kept: the runs and `measurements.json`; the spec's B.1 to B.3 state the numbers.

## Run again

```bash
git worktree add WORKTREE b8f352d14 && git -C WORKTREE apply "$PWD/roadmap/measurements/2026-12-10-emitter-design-by-generator/experiment.patch"
./roadmap/measurements/2026-12-10-emitter-design-by-generator/make_twins.sh WORK_DIR
# set the paths (README of roadmap/measurements/), then per twin and case:
SIMPARAMS=full_year_900s_kpis_only.simulation.yaml ./run_twin.sh twin_rad_after twin_rad_before/hp_rad.energy_system.yaml after
./run_reno.sh i_hp_house_radiators_empty_package after
python extract.py && python derived.py
```
