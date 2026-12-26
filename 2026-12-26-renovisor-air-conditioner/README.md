# RenoVisor houses with an air conditioner

- `measure.py`: translates a house, simulates May to September 2019 and prints one line `RESULT {...}`. The houses come from RenoVisor's
  tests: `nl` is a Dutch terraced house of 110 m2 with a cooling set temperature of 25 °C, `ie` the contract's worked example with 24 °C.
  The nine units are listed in the script. `eu25` and `eu35` state the points of an EU data sheet, `eu25at35only` and `eu35at35only` only
  the one at 35 °C.
- `all.sh`: every case at 60 and 900 s, two at a time, about ten minutes on six cores.
- `after.txt`: run on 2026-12-26 on `ef7bb7522`. The same cases on 2026-12-25, with the code of #1876, gave the same figures.
- `before.txt`: run on 2026-12-25 on `b158b29b6`, where RenoVisor still used `SimpleAirConditioner`, with an earlier form of the script. There
  `cool` and `el` are kWh, `warm05` the hours more than 0.5 K above the set temperature outside the heating season, `run_h` the
  hours in which the unit ran, and `eu` is today's `eu25`.

## Run again

```bash
export WORKTREE=<checkout of the base commit> WORK_DIR=<empty directory>
./all.sh after.txt
CASES="nl_none nl_one nl_full nl_eu35 nl_eu25 nl_vrf ie_none ie_one" ./all.sh before.txt   # on b158b29b6
```
