#!/bin/bash
# usage: run_all.sh variant... ; runs every request of req/ on each weather variant, one simulation at a time.
export PYTHONPATH=WORKTREE
export HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT
export PATH=GRAPHVIZ_BIN:$PATH
export HISIM_CACHE_DIRECTORIES=WORK_DIR/renovisor-weather-year/cache:HISIM_CACHE
PY=python
D=WORK_DIR/renovisor-weather-year
TARGET=WORKTREE/hisim/inputs/weather/NSRDB_15min/Dublin/165308_53.37_-6.26_2019.csv
cd $D
for v in "$@"; do
  cp $D/weather_variants/$v.csv $TARGET
  for r in st_hp4 gas_pv; do
    while [ $(pgrep -fc "run_variant|time_variant|run_energy_system|hisim.renovisor") -ge 2 ] || [ $(free -g | awk '/Mem:/{print $7}') -lt 6 ]; do sleep 20; done
    start=$(date +%s)
    $PY -m hisim.renovisor run req/$r.json --out out/${r}__$v --period full_year > logs/${r}__$v.log 2>&1
    echo "exit $? $(( $(date +%s)-start ))s" >> logs/${r}__$v.log
    echo "$r $v $(tail -n 1 logs/${r}__$v.log)"
  done
done
cp $D/weather_variants/nsrdb_2019_shipped.csv $TARGET
git -C WORKTREE status --short
