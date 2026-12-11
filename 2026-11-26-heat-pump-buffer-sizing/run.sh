#!/bin/bash
# run.sh <case> <params-stem> -> raw/<params-stem>_<case>.*  (case e.g. 20lpkw, 20lpkw_radiator, 50lpkw_ems)
export PYTHONPATH=WORKTREE HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT PATH=GRAPHVIZ_BIN:$PATH
D=WORK_DIR/buffer-sizing-review
cd WORKTREE
python $D/run_case.py $D/yaml/buffer_$1.energy_system.yaml $D/params/$2_kpis.simulation.yaml $2_$1 > $D/raw/$2_$1.log 2>&1
echo "exit $? $2_$1" >> $D/raw/$2_$1.log
tail -1 $D/raw/$2_$1.log
