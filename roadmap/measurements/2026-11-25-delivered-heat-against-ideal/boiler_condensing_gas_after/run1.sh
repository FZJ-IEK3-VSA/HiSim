#!/bin/bash
# usage: run1.sh name period tag
export PYTHONPATH=WORKTREE
export HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT
export PATH=GRAPHVIZ_BIN:$PATH
export HISIM_CACHE_DIRECTORIES=WORK_DIR/rvi-cache:HISIM_CACHE
PY=python
cd WORK_DIR/boiler-basis
start=$(date +%s)
$PY -m hisim.renovisor run WORK_DIR/rvi-runs/req/$1.json --out out/$3_$1_$2 --period $2 > logs/$3_$1_$2.log 2>&1
echo "exit $? $(( $(date +%s)-start ))s" >> logs/$3_$1_$2.log
