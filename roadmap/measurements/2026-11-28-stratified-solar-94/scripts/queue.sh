#!/bin/bash
S=WORK_DIR/stratified-solar-94
r() { $S/scripts/run.sh $1 year2019_900s $1 > /dev/null; }
(r hp4_mixed; r hp4_strat; r gas4_mixed; r gas4_strat; r gas0_mixed; r gas0_strat) &
(r hp10_mixed; r hp10_strat; r gas6_mixed; r gas6_strat; r gas10_mixed; r gas10_strat) &
wait
echo ALLDONE > $S/logs/queue.done
