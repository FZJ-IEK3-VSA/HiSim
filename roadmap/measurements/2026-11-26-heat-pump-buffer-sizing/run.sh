#!/bin/bash
# run.sh <lpk> <params-stem>  -> raw/<params-stem>_<lpk>lpkw.*
export PYTHONPATH=WORKTREE HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT PATH=GRAPHVIZ_BIN:$PATH
D=WORK_DIR/buffer-sizing-review
cd WORKTREE
python $D/run_case.py $D/yaml/buffer_$1lpkw.energy_system.yaml $D/params/$2_kpis.simulation.yaml $2_$1lpkw > $D/raw/$2_$1lpkw.log 2>&1
echo "exit $? $2_$1lpkw" >> $D/raw/$2_$1lpkw.log
tail -1 $D/raw/$2_$1lpkw.log
