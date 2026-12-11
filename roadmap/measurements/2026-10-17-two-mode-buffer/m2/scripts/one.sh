#!/bin/bash
# one.sh <variant-label> <worktree> <twin-file-stem> <dt-or-tag> <params-file> [suffix]
v=$1; wt=$2; t=$3; dt=$4; p=$5; suf=$6
R=WORK_DIR/m2-runs
B=WORK_DIR/buffermodels-runs
w=$R/runs/${v}_${t}_${dt}${suf:+_$suf}
rm -rf $w; mkdir -p $w
export PYTHONPATH=$wt
export TMPDIR=WORK_DIR/tmp-m2
export HISIM_CACHE_DIR=$R/cache
export MPLBACKEND=Agg
cd $w
/usr/bin/time -v python $R/scripts/run.py $v $B/energy_systems/M_household_${t}.energy_system.yaml $p $w > $w/stdout.txt 2> $w/stderr.txt
echo "rc=$?" >> $w/stdout.txt
