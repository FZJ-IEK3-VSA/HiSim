#!/bin/bash
# Run the given energy-system files one after another for one week at 900 s; keep only the four renderer inputs.
WT=WORKTREE
OUT=WORK_DIR/sankey-auto-try
export PYTHONPATH=$WT HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT PATH=GRAPHVIZ_BIN:$PATH
cd $WT
for stem in "$@"; do
  mkdir -p $OUT/runs/$stem
  tmp=$OUT/runs/$stem/result
  rm -rf $tmp
  start=$(date +%s)
  timeout 1800 python -m hisim.cli energy-system run --result-dir $tmp \
     energy_systems/$stem.energy_system.yaml $OUT/one_week_900s_energy_balance.simulation.yaml > $OUT/logs/$stem.log 2>&1
  code=$?
  echo "$stem rc=$code $(( $(date +%s) - start ))s" >> $OUT/logs/_status.txt
  cp $tmp/energy_sankeys/energy_sankey.json $tmp/balance_report.json $tmp/all_kpis.json $tmp/realized.energy_system.yaml $OUT/runs/$stem/ 2>/dev/null
  rm -rf $tmp
done
echo "QUEUE DONE $*" >> $OUT/logs/_status.txt
