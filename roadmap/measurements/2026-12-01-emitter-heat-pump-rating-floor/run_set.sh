#!/bin/bash
# usage: run_set.sh <worktree> <label>; runs the three requests one after another, full year, KPIs only.
WT=$1; LABEL=$2; D=WORK_DIR/emitter-pr2
export PYTHONPATH=$WT HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT HISIM_CACHE_DIRECTORIES=HISIM_CACHE PATH=GRAPHVIZ_BIN:$PATH
for R in mockup ie_envelope_hp_kept_radiators ie_unrenovated_hp_kept_radiators; do
  OUT=$D/runs/$LABEL/$R; rm -rf $OUT; mkdir -p $OUT
  (cd $WT && python -m hisim.renovisor run $D/requests/$R.yaml --out $OUT --period full_year > $OUT.log 2>&1; echo "exit $?" >> $OUT.log)
done
