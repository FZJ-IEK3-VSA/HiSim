#!/bin/bash
# one.sh <variant-label> <worktree> <twin-file-stem> <dt-or-tag> <params-file> [suffix]
# Runs scripts/run.py on WORK_DIR/energy_systems/household_<twin>.energy_system.yaml (the README's variant table).
v=$1; wt=$2; t=$3; dt=$4; p=$5; suf=$6
R=WORK_DIR/runs
w=$R/${v}_${t}_${dt}${suf:+_$suf}
rm -rf $w; mkdir -p $w
export PYTHONPATH=$wt
export TMPDIR=WORK_DIR/tmp
export HISIM_CACHE_DIR=WORK_DIR/cache
export MPLBACKEND=Agg
cd $w
/usr/bin/time -v python WORK_DIR/scripts/run.py $v WORK_DIR/energy_systems/household_${t}.energy_system.yaml $p $w > $w/stdout.txt 2> $w/stderr.txt
echo "rc=$?" >> $w/stdout.txt
