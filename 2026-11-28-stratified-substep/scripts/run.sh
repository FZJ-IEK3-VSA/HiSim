#!/bin/bash
# run.sh <system short name> <params name> <label>
cd WORKTREE
export PYTHONPATH=WORKTREE
export HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT
export PATH=GRAPHVIZ_BIN:$PATH
export HISIM_CACHE_DIRECTORIES=WORK_DIR/stratified-substep/cache:HISIM_CACHE
S=WORK_DIR/stratified-substep
mkdir -p $S/logs
python $S/scripts/run_variant.py $S/systems/$1.energy_system.yaml $S/params/$2.simulation.yaml $3 > $S/logs/$3.log 2>&1
echo "exit $? $3" >> $S/logs/$3.log
tail -3 $S/logs/$3.log
