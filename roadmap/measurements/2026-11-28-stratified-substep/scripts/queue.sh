#!/bin/bash
# Run the full-year variants, two at a time.
S=WORK_DIR/stratified-substep
run() { $S/scripts/run.sh "$@" > /dev/null; }
(run hp_strat_sub year_60s hp_strat_60; run hp_strat_sub year_900s hp_strat_sub_900; run hp_strat_sub year_3600s hp_strat_sub_3600; run hp_mixed year_900s hp_mixed_900; run hp_mixed year_3600s hp_mixed_3600; run hp_mixed year_60s hp_mixed_60) &
(run gas_strat_sub year_60s gas_strat_60; run gas_strat_sub year_900s gas_strat_sub_900; run gas_strat_sub year_3600s gas_strat_sub_3600; run gas_mixed year_900s gas_mixed_900; run gas_mixed year_3600s gas_mixed_3600; run gas_mixed year_60s gas_mixed_60) &
wait
echo ALLDONE > $S/logs/queue.done
