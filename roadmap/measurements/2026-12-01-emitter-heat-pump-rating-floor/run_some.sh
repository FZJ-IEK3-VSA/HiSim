#!/bin/bash
# usage: run_some.sh <worktree> <label> <request>...; full year, KPIs only, one at a time.
WT=$1; LABEL=$2; shift 2; D=WORK_DIR/emitter-pr2
export PYTHONPATH=$WT HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT HISIM_CACHE_DIRECTORIES=HISIM_CACHE PATH=GRAPHVIZ_BIN:$PATH
for R in "$@"; do
  OUT=$D/runs/$LABEL/$R; rm -rf $OUT; mkdir -p $OUT
  (cd $WT && python -m hisim.renovisor run $D/requests/$R.yaml --out $OUT --period full_year > $OUT.log 2>&1; echo "exit $?" >> $OUT.log)
done
