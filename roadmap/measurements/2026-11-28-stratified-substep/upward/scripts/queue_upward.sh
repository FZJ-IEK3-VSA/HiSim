#!/bin/bash
# Runs the upward-only evaluation one simulation at a time. Before each run it waits until no simulation matching the
# shared pattern runs machine-wide (this script's own shell does not match the pattern, so 0 here equals a count of 1,
# the querying shell, from an interactive shell) and at least 6 GB are available.
U=WORK_DIR/stratified-substep/upward
S=WORK_DIR/stratified-substep
cd WORKTREE
export PYTHONPATH=WORKTREE
export HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT
export PATH=GRAPHVIZ_BIN:$PATH
export HISIM_CACHE_DIRECTORIES=WORK_DIR/stratified-substep/cache:HISIM_CACHE

wait_for_slot() {
  while true; do
    n=$(pgrep -fc "run_variant|time_variant|run_energy_system|hisim.renovisor")
    avail_kb=$(awk '/MemAvailable/ {print $2}' /proc/meminfo)
    if [ "$n" -eq 0 ] && [ "$avail_kb" -ge 6291456 ]; then return; fi
    sleep 10
  done
}

run() {  # run <system> <params> <label>
  if [ -f $U/results/$3/run_stats.json ]; then echo "skip $3" >> $U/logs/queue.log; return; fi
  wait_for_slot
  echo "$(date +%T) start $3" >> $U/logs/queue.log
  python $U/scripts/run_variant_timed.py \
    $U/systems/$1.energy_system.yaml $S/params/$2.simulation.yaml $3 > $U/logs/$3.log 2>&1
  echo "exit $? $3" >> $U/logs/$3.log
  echo "$(date +%T) end $3 $(tail -1 $U/logs/$3.log)" >> $U/logs/queue.log
}

for job in "$@"; do
  set -- $job
  run "$1" "$2" "$3"
done
echo ALLDONE >> $U/logs/queue.log
