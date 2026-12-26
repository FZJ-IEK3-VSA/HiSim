# How often the deleted simple air conditioner started, before and after #1638

- `house.energy_system.yaml`: the recorded house `simple_air_conditioner_household_building_sizer` (121.2 m2, Aachen, 2 kW) with the
  household profile that HiSim ships.
- `measure.py`: runs the house with one of several controllers, put into the class at run time. The spec uses two: `main` is the code before
  #1638, `pr` the controller of #1638, which decides on the room of the step before. The other ones are trials that led to the spec's design.
- `results.txt`: the first July week of 2021 at 60 s and May to September 2021 at 900 s, run again on 2026-12-26.

The 126.06 kWh of §1 are not printed by the script. They were computed from the same 900 s run of `main`, by letting the unit calculate with
the step's own temperatures in the forced steps too.

## Run again

```bash
export PYTHONPATH=<checkout of 7966431bf>
for v in main pr; do
  python measure.py $v 2021-07-01 2021-07-08 60 "$WORK_DIR/run"
  python measure.py $v 2021-05-01 2021-10-01 900 "$WORK_DIR/run"
done
```
