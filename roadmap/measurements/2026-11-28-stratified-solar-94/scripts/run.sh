#!/bin/bash
# run.sh <system name> <params name> <label>
cd WORKTREE
export PYTHONPATH=WORKTREE
export HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT
export PATH=GRAPHVIZ_BIN:$PATH
S=WORK_DIR/stratified-solar-94
mkdir -p $S/cache
export HISIM_CACHE_DIRECTORIES=$S/cache:WORK_DIR/rvi-cache:HISIM_CACHE
start=$(date +%s)
python $S/scripts/run_variant.py $S/systems/$1.energy_system.yaml $S/params/$2.simulation.yaml $3 > $S/logs/$3.log 2>&1
echo "exit $? $(( $(date +%s)-start ))s $3" >> $S/logs/$3.log
tail -2 $S/logs/$3.log
