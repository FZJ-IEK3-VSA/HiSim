#!/bin/bash
# usage: run_one.sh <house e.g. 02.002> <gen: hp> <emitter: r70o|r70|r55|f35> <period: jan|oct|year> <dt> <variant>
# A copy of emitter-runs/scripts/run_one.sh (the 2026-11-03 campaign) for bead hisim-ems-raise-within-step-er89, restricted
# to the P-valve pv (band 2 K, closes 0.5 K above the set point, heat entry by emitter type, secant step, hold 1e-4):
#   pvnl     the valve reads the energy manager's raise on every pass (today; the "nolatch" runs of 2026-11-03)
#   pvlat    the valve latches the raise at the step's first pass (option a; the "pv" runs of 2026-11-03)
#   pvhB     pvnl plus hysteresis on the surplus of total width B W, centred on 0: the raise switches on above +B/2 and
#            off below -B/2; inside it keeps the previous converged step's decision (option b)
#   pvhpB    as pvhB, but the band is [0, B]: on above B, off below 0 (no grid electricity keeps a raise)
# Worktree: d3a1ddc3c + emitter-runs/prototype_emitter.patch + the ER89 prototype lines (EMS_HYST_ON_W / EMS_HYST_OFF_W,
# the per-pass raise log ems_decisions, PVSystem columns in q1_steps.csv.gz).
set -u
house=$1; gen=$2; emitter=$3; period=$4; dt=$5; variant=$6
src=WORK_DIR/emitter-runs
base=WORK_DIR/er89-measure
wt=WORKTREE
name=${house}_${gen}_${emitter}_${period}_${dt}_${variant}
dir=$base/runs/$name
rm -rf "$dir"; mkdir -p "$dir"
declare -A LOAD=( [02.001]=16269.9 [02.002]=6030.21 [02.003]=3596.19 [06.001]=11790.12 [06.002]=5804.5 [06.003]=3785.6 [12.001]=4475.1 )
case $emitter in
  r70o) hs=RADIATOR; load=${LOAD[${house%%.*}.001]}; entry=radiator;;
  r70) hs=RADIATOR; load=${LOAD[$house]}; entry=radiator;;
  r55) hs=LOW_TEMPERATURE_RADIATOR; load=${LOAD[$house]}; entry=radiator;;
  f35) hs=FLOORHEATING; load=${LOAD[$house]}; entry=floor;;
  *) echo "unknown emitter $emitter"; exit 2;;
esac
if [ "$gen" = hp ]; then es=household_heatpump_building_sizer; else es=household_gas_building_sizer; fi
code="DE.N.SFH.${house%%.*}.Gen.ReEx.001.${house##*.}"
python - "$src/inputs/$es.energy_system.yaml" "$dir/$es.energy_system.yaml" "$code" "$hs" <<'PY'
import sys, yaml
src, dst, code, hs = sys.argv[1:]
d = yaml.safe_load(open(src))
d["components"]["Building"]["config"]["building_code"] = code
d["components"]["HeatDistributionController"].setdefault("config", {})["heating_system"] = hs
d["components"]["HeatDistributionSystem"]["inputs"].append("HeatingCurveController")
yaml.safe_dump(d, open(dst, "w"), sort_keys=False)
PY
cp $src/inputs/${period}_${dt}.simulation.yaml "$dir/sim.simulation.yaml"
unset EMITTER_MIX PVALVE_PREAIR PVALVE_LATCH PVALVE_TI Q1_VARIANT Q1_HEAT_ENTRY PVALVE_BAND PVALVE_ALPHA PVALVE_TOP PVALVE_HOLD EMITTER_LAW EMITTER_CURVE EMITTER_DESIGN_LOAD_W EMS_HYST_ON_W EMS_HYST_OFF_W
export EMITTER_DESIGN_LOAD_W=$load
export Q1_VARIANT=pv PVALVE_ALPHA=s PVALVE_HOLD=1e-4 PVALVE_BAND=2 PVALVE_TOP=0.5 Q1_HEAT_ENTRY=$entry PVALVE_LATCH=0
case $variant in
  pvnl) ;;
  pvlat) export PVALVE_LATCH=1;;
  pvhp*) b=${variant#pvhp}; export EMS_HYST_ON_W=$b EMS_HYST_OFF_W=0;;
  pvh*) b=${variant#pvh}; export EMS_HYST_ON_W=$(awk "BEGIN{print $b/2}") EMS_HYST_OFF_W=$(awk "BEGIN{print -$b/2}");;
  *) echo "unknown variant $variant"; exit 2;;
esac
export PYTHONPATH=$wt HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT
env | grep -E "^(PVALVE|Q1_|EMITTER|EMS_)" | sort > "$dir/env.txt"
cd "$dir"
start=$(date +%s)
load1=$(cut -d' ' -f1 /proc/loadavg)
python $wt/hisim/hisim_main.py "$dir/$es.energy_system.yaml" "$dir/sim.simulation.yaml" > "$dir/run.log" 2>&1
rc=$?
f=$(ls "$dir"/results/*/q1_steps.csv.gz 2>/dev/null | head -1)
[ -n "$f" ] && cp "$f" "$dir/q1_steps.csv.gz"
t=$(ls "$dir"/results/*/q1_loop_time.txt 2>/dev/null | head -1)
[ -n "$t" ] && { cat "$t" | tr -d '\n'; echo " $load1"; } > "$dir/loop_time.txt"
n=$(ls "$dir"/results/*/q1_newton.txt 2>/dev/null | head -1)
[ -n "$n" ] && cp "$n" "$dir/newton.txt"
rm -rf "$dir/results"; rm -f "$dir"/*.yaml; gzip -f "$dir/run.log"
echo "$name rc=$rc total=$(( $(date +%s)-start ))s loop=$(cat $dir/loop_time.txt 2>/dev/null)"
