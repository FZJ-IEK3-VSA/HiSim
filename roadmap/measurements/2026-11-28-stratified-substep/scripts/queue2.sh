#!/bin/bash
S=WORK_DIR/stratified-substep
until [ -f $S/logs/queue.done ]; do sleep 20; done
run() { $S/scripts/run.sh "$@" > /dev/null; }
(run gas_strat_fix60 year_900s gas_strat_fix60_900; run hp_strat_fix60 year_900s hp_strat_fix60_900) &
(run gas_strat_fix60 year_3600s gas_strat_fix60_3600; run hp_strat_fix60 year_3600s hp_strat_fix60_3600) &
wait
echo ALLDONE > $S/logs/queue2.done
