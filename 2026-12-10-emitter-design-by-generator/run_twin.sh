#!/bin/bash
# usage: run_twin.sh <dir> <yaml> <before|after>
export PYTHONPATH=WORKTREE
export HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT
export HISIM_CACHE_DIRECTORIES=HISIM_CACHE
export PATH=GRAPHVIZ_BIN:$PATH
if [ "$3" = after ]; then export HISIM_EXPERIMENT_EMITTER_GENERATOR=heat_pump; else unset HISIM_EXPERIMENT_EMITTER_GENERATOR; fi
cd "$1"
/usr/bin/time -v python WORKTREE/hisim/hisim_main.py "$2" ${SIMPARAMS:-WORKTREE/simulation_parameters/2021_15min_kpis_costs_scenarios.simulation.yaml} > run.log 2>&1
echo "exit $?" >> run.log
