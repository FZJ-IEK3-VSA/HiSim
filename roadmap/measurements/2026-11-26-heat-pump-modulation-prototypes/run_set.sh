#!/bin/bash
# Usage: run_set.sh <prefix>   runs jan/apr x 60/900 x 20/50 l/kW, two at a time
export PYTHONPATH=WORKTREE HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT PATH=GRAPHVIZ_BIN:$PATH
PY=python
P=WORK_DIR/hp-modulation
prefix=$1
cd $P
for month in jan apr; do
  for step in 60 900; do
    for lpkw in 20 50; do
      tag=${prefix}_${month}_${step}_${lpkw}
      $PY run_case.py yaml/buffer_${lpkw}lpkw${2}.energy_system.yaml params/${month}_${step}_kpis.simulation.yaml $tag > raw/$tag.log 2>&1 &
    done
    wait
  done
done
echo ALLDONE $prefix
