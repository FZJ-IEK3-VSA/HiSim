#!/bin/bash
# Layer-count runs, one simulation at a time with the same machine-wide gate as queue_upward.sh.
# Jobs: "<case> <N>" with case hp4 (RenoVisor st_hp4, worktree wt-strat-substep2, Dublin 2019) or hh (prototype twin, wt-strat-substep).
U=WORK_DIR/stratified-substep/upward
S=WORK_DIR/stratified-substep
S2=WORK_DIR/stratified-solar-94
export HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT
export PATH=GRAPHVIZ_BIN:$PATH
export RESULTS_ROOT=$U/layers
wait_for_slot() {
  while true; do
    n=$(pgrep -fc "run_variant|time_variant|run_energy_system|hisim.renovisor")
    avail_kb=$(awk '/MemAvailable/ {print $2}' /proc/meminfo)
    if [ "$n" -eq 0 ] && [ "$avail_kb" -ge 6291456 ]; then return; fi
    sleep 10
  done
}
for job in "$@"; do
  set -- $job; case_=$1; N=$2; label=${case_}_n$N
  if [ -f $U/layers/$label/run_stats.json ]; then continue; fi
  if [ $case_ = hp4 ]; then
    W=WORKTREE_PLR; P=$S2/params/year2019_900s.simulation.yaml
    export HISIM_CACHE_DIRECTORIES=$S2/cache:WORK_DIR/rvi-cache:HISIM_CACHE
  else
    W=WORKTREE; P=$S/params/year_900s.simulation.yaml
    export HISIM_CACHE_DIRECTORIES=$S/cache:HISIM_CACHE
  fi
  export PYTHONPATH=$W; cd $W
  wait_for_slot
  echo "$(date +%T) start $label" >> $U/logs/queue_layers.log
  python $U/scripts/run_variant_timed.py $U/systems/layers/$label.energy_system.yaml $P $label > $U/logs/$label.log 2>&1
  echo "exit $? $label" >> $U/logs/$label.log
  echo "$(date +%T) end $label $(tail -1 $U/logs/$label.log)" >> $U/logs/queue_layers.log
done
echo ALLDONE >> $U/logs/queue_layers.log
