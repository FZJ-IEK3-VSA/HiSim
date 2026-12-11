#!/bin/bash
# one.sh <energy_system.yaml> <label>
R=WORK_DIR/rs/dryrun; wt=WORK_DIR/rs/wt-circuits-spec
es=$1; label=$2
w=$R/runs/$label
rm -rf $w; mkdir -p $w
export PYTHONPATH=$wt TMPDIR=$R/tmp HISIM_CACHE_DIR=WORK_DIR/4awa/cache MPLBACKEND=Agg
cd $w
python $R/scripts/run.py $wt $es $R/w900.simulation.yaml $w > $w/stdout.txt 2> $w/stderr.txt
echo "rc=$?" >> $w/stdout.txt
