#!/bin/bash
# Phase A: every timed 900/3600 s run one at a time, started only when no other simulation runs machine-wide (clean
# timing) and >= 6 GB are free. Phase B: the two 60 s references side by side (at most 2 simulations machine-wide).
C=WORK_DIR/stratified-substep/combined
S=WORK_DIR/stratified-substep
S2=WORK_DIR/stratified-solar-94
W=WORKTREE
cd $W
export PYTHONPATH=$W HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT
export PATH=GRAPHVIZ_BIN:$PATH RESULTS_ROOT=$C/results
PY=python
wait_for_slot() {  # wait_for_slot <max running>
  while true; do
    n=$(pgrep -fc "run_variant|time_variant|run_energy_system|hisim.renovisor")
    avail_kb=$(awk '/MemAvailable/ {print $2}' /proc/meminfo)
    if [ "$n" -lt "$1" ] && [ "$avail_kb" -ge 6291456 ]; then return; fi
    sleep 10
  done
}
run() {  # run <system> <params file> <label> <twin|rv> <max running>
  if [ -f $C/results/$3/run_stats.json ]; then echo "skip $3" >> $C/logs/queue.log; return; fi
  if [ $4 = rv ]; then export HISIM_CACHE_DIRECTORIES=$S2/cache:WORK_DIR/rvi-cache:HISIM_CACHE
  else export HISIM_CACHE_DIRECTORIES=$S/cache:HISIM_CACHE; fi
  wait_for_slot $5
  echo "$(date +%T) start $3" >> $C/logs/queue.log
  $PY $C/scripts/run_variant_timed.py $C/systems/$1.energy_system.yaml $2 $3 > $C/logs/$3.log 2>&1
  echo "exit $? $3" >> $C/logs/$3.log
  echo "$(date +%T) end $3 $(tail -1 $C/logs/$3.log)" >> $C/logs/queue.log
}
if [ "$1" != B ]; then
  for t in hp gas; do
    m=${t}_mixed; [ $t = hp ] && m=hp_mixed_plr
    for dt in 900 3600; do
      run ${t}_comb_n20 $S/params/year_${dt}s.simulation.yaml ${t}_comb_${dt} twin 1
      run ${t}_fix_n20 $S/params/year_${dt}s.simulation.yaml ${t}_fix_${dt} twin 1
      run $m $S/params/year_${dt}s.simulation.yaml ${t}_mixed_${dt} twin 1
    done
  done
  for c in hp4 hp10 gas0 gas4 gas6 gas10; do
    for v in comb_n20 fix_n20 mixed; do
      run ${c}_$v $S2/params/year2019_900s.simulation.yaml ${c}_${v%_n20}_900 rv 1
    done
  done
fi
run hp_comb_n20 $S/params/year_60s.simulation.yaml hp_comb_60 twin 2 &
sleep 60
run gas_comb_n20 $S/params/year_60s.simulation.yaml gas_comb_60 twin 2 &
wait
echo ALLDONE >> $C/logs/queue.log
