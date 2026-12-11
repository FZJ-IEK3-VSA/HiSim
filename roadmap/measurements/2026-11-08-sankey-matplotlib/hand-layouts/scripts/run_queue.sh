#!/bin/bash
# Run the given energy systems one after another (2021, 900 s, energy balance export) on the worktree's main;
# keep only the JSON files the drawing needs, delete the rest of each result directory right away.
WT=WORKTREE
OUT=WORK_DIR/sankey-matplotlib-proto
export PYTHONPATH=$WT HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT
cd $WT
for stem in "$@"; do
  mkdir -p $OUT/runs/$stem
  tmp=$OUT/runs/$stem/result
  echo "=== $stem start $(date +%T)"
  timeout 1800 python -m hisim.cli energy-system run --result-dir $tmp \
     energy_systems/$stem.energy_system.yaml $OUT/full_year_900s_energy_balance.simulation.yaml > $OUT/runs/$stem/run.log 2>&1
  code=$?
  echo "=== $stem exit $code $(date +%T)"
  cp $tmp/energy_sankeys/energy_sankey.json $tmp/balance_report.json $tmp/all_kpis.json $tmp/realized.energy_system.yaml $OUT/runs/$stem/ 2>/dev/null
  rm -rf $tmp
done
