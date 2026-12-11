#!/bin/bash
# usage: run_reno.sh <case> <before|after>
export PYTHONPATH=WORKTREE
export HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT
export HISIM_CACHE_DIRECTORIES=HISIM_CACHE
export PATH=GRAPHVIZ_BIN:$PATH
if [ "$2" = after ]; then export HISIM_EXPERIMENT_EMITTER_GENERATOR=heat_pump; else unset HISIM_EXPERIMENT_EMITTER_GENERATOR; fi
B=WORK_DIR/emitter-by-generator
mkdir -p $B/reno/$1_$2
cd $B/reno/$1_$2
python -m hisim.renovisor run $B/requests/$1.yaml --out $B/reno/$1_$2/out --period full_year > run.log 2>&1
echo "exit $?" >> run.log
