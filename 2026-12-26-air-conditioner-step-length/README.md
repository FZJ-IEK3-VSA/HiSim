# The air conditioner at 60, 900 and 3600 s

Measured on 2026-12-25 while the unit was built and run again on 2026-12-26 on `ef7bb7522`, with the same figures. The files here are those
of the second run.

- `houses/aachen_<share>.energy_system.yaml`: the recorded house `simple_air_conditioner_household_building_sizer` (121.2 m2,
  Aachen) with an `AirConditioner` of 2 kW and an efficiency of 3.75 at 35 °C, cooling only, a cooling set temperature of 24 °C and the
  minimum power share of the file name.
- `houses/seville_<share>.energy_system.yaml`: `energy_systems/air_conditioned_house.energy_system.yaml` (170.5 m2, Seville) with that
  minimum power share. The house's own is 1300 / 3500 = 0.3714.
- `measure.py`: runs one house and prints one line `RESULT {...}`. `AIM=first` replaces the rule of the long steps by the first design, and
  `PART_LOAD_ABOVE=3600` runs the controller of the short steps up to 3600 s.
- `all.sh`: every run, two at a time, about five minutes on six cores.
- `season.txt`: the runs behind the tables of the spec: Aachen from May to September 2021, Seville over the year 2021.
- `days.txt`: the same for a few days, from the state the simulation starts with.

In a result line the four numbers of `cooling_kwh_electricity_kwh_starts_air` are kWh of cooling, kWh of electricity while cooling, the starts and the
air temperature weighted with the cooling, in °C; the same for heating. `hours_below_19_5_in_season` counts only days of the heating season.

## Run again

```bash
export WORKTREE=<checkout of ef7bb7522> WORK_DIR=<empty directory>
rm season.txt days.txt
./all.sh
```
