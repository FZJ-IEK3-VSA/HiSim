#!/bin/bash
# usage: run_one.sh <house e.g. 02.002> <gen: gas|hp> <emitter: r70o|r70|r55|f35> <period: jan|oct|year> <dt> <variant> [tag]
#   emitter: r70o = radiator 70/55 sized for the class's unrenovated (.001) house; r70 / r55 / f35 = radiator 70/55,
#            low-temperature radiator 55/45, floor 35/28, each sized for the house's own heating load
#   variant: base (ideal delivery, heat into the air node), cap (ideal demand capped by the EN 442 law at full flow),
#            pv (P-valve band 2 K, closes 0.5 K above set point, heat enters by emitter type), pvair (pv, heat into air),
#            pvc / pvcair (band centred: closes 1 K above set point), pv0 / pv0air (closes at the set point),
#            pvexp (pv with the earlier exponential constant-UA law), pvb1 / pvb15 (band 1 K / 1.5 K, centred),
#            today (ideal delivery, curve not derived: today's main line),
#            pvpi / pvpiair (centred band 2 K plus integral action, T_i = 1 h), suffix A (valve reads the air temperature
#            before the occupants' airing reset: pvA, pvpiA, pvpiairA), pvsurf / pvpisurfA (floor heat into the surface
#            node), pvsb (bracketed secant), pvmix / pvmixsb / pvpimixsbA (mixing valve limits the supply to the curve),
#            pvL (latched EMS raise; now the default of every P-valve variant, PVALVE_LATCH_DEFAULT=0 switches it off)
# The worktree $base/wt is origin/main d3a1ddc3c with prototype_emitter.patch applied; env.txt in a run directory lists
# the switches it ran with (runs without env.txt ran before the latch became the default; *_nolatch keep those).
set -u
house=$1; gen=$2; emitter=$3; period=$4; dt=$5; variant=$6; tag=${7:-}
base=WORK_DIR/emitter-runs
wt=$base/wt
name=${house}_${gen}_${emitter}_${period}_${dt}_${variant}${tag:+_$tag}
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
python - "$base/inputs/$es.energy_system.yaml" "$dir/$es.energy_system.yaml" "$code" "$hs" <<'PY'
import sys, yaml
src, dst, code, hs = sys.argv[1:]
d = yaml.safe_load(open(src))
d["components"]["Building"]["config"]["building_code"] = code
d["components"]["HeatDistributionController"].setdefault("config", {})["heating_system"] = hs
d["components"]["HeatDistributionSystem"]["inputs"].append("HeatingCurveController")
yaml.safe_dump(d, open(dst, "w"), sort_keys=False)
PY
cp $base/inputs/${period}_${dt}.simulation.yaml "$dir/sim.simulation.yaml"
unset EMITTER_MIX PVALVE_PREAIR PVALVE_LATCH PVALVE_TI Q1_VARIANT Q1_HEAT_ENTRY PVALVE_BAND PVALVE_ALPHA PVALVE_TOP PVALVE_HOLD EMITTER_LAW EMITTER_CURVE EMITTER_DESIGN_LOAD_W
export EMITTER_DESIGN_LOAD_W=$load
pv() { export Q1_VARIANT=pv PVALVE_ALPHA=s PVALVE_HOLD=1e-4 PVALVE_BAND=$1 PVALVE_TOP=$2 Q1_HEAT_ENTRY=$3 PVALVE_LATCH=${PVALVE_LATCH_DEFAULT:-1}; }
case $variant in
  base) export Q1_HEAT_ENTRY=air;;
  today) export Q1_HEAT_ENTRY=air EMITTER_CURVE=today;;
  cap) export Q1_VARIANT=cap Q1_HEAT_ENTRY=air;;
  pv) pv 2 0.5 $entry;;
  pvair) pv 2 0.5 air;;
  pvc) pv 2 1 $entry;;
  pvcair) pv 2 1 air;;
  pv0) pv 2 0 $entry;;
  pv0air) pv 2 0 air;;
  pvexp) pv 2 0.5 $entry; export EMITTER_LAW=exp;;
  pvb1) pv 1 0.5 $entry;;
  pvb15) pv 1.5 0.75 $entry;;
  pvpi) pv 2 1 $entry; export PVALVE_TI=3600;;
  pvL) pv 2 0.5 $entry; export PVALVE_LATCH=1;;
  pvA) pv 2 0.5 $entry; export PVALVE_PREAIR=1;;
  pvpiA) pv 2 1 $entry; export PVALVE_TI=3600 PVALVE_PREAIR=1;;
  pvpiairA) pv 2 1 air; export PVALVE_TI=3600 PVALVE_PREAIR=1;;
  pvsurf) pv 2 0.5 surface;;
  pvmix) pv 2 0.5 $entry; export EMITTER_MIX=1;;
  pvsb) pv 2 0.5 $entry; export PVALVE_ALPHA=sb;;
  pvmixsb) pv 2 0.5 $entry; export EMITTER_MIX=1 PVALVE_ALPHA=sb;;
  pvpimixsbA) pv 2 1 $entry; export PVALVE_TI=3600 EMITTER_MIX=1 PVALVE_ALPHA=sb PVALVE_PREAIR=1;;
  pvpisurfA) pv 2 1 surface; export PVALVE_TI=3600 PVALVE_PREAIR=1;;
  pvpiair) pv 2 1 air; export PVALVE_TI=3600;;
  *) echo "unknown variant $variant"; exit 2;;
esac
export PYTHONPATH=$wt HISIM_LPG_BINARY_ROOT=LPG_BINARY_ROOT
env | grep -E "^(PVALVE|Q1_|EMITTER)" | sort > "$dir/env.txt"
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
