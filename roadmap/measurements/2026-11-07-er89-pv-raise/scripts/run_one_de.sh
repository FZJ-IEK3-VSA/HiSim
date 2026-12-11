#!/bin/bash
# usage: run_one_de.sh <house e.g. 02.002> <gen: hp> <emitter: r70o|r70|r55|f35> <period: jan|oct|year> <dt> <variant>
# The ER89 d/e measurement (2026-11-07, second round): run_one.sh with the d/e prototype worktree and runs in runs_de/.
#   pvnl     today (= option c): the valve reads the raise on every pass, main's +-0.01 W band
#   pvlat    option a: the valve latches the raise at the step's first pass
#   pvh2000  option b: hysteresis 2 kW centred on 0
#   pvd1     option d1: raise if the budget (surplus after the battery with the heat pump's own need served) covers
#            the extra draw at full load
#   pvd2     option d2: raise if the budget covers the extra draw at the minimum power + 100 W
#   pve      option e: PV mode with a power target, enable at P_min + 100 W, cross-step hysteresis down to P_min - 100 W
#   pvenh    option e without the cross-step hysteresis
#   pvef     option e with the own need the energy manager reads frozen at the controller's first pass of the step
# d/e run with the valve reading the raise on every pass (PVALVE_LATCH=0), as today.
set -u
house=$1; gen=$2; emitter=$3; period=$4; dt=$5; variant=$6
src=WORK_DIR/emitter-runs
base=WORK_DIR/er89-measure
wt=WORKTREE
name=${house}_${gen}_${emitter}_${period}_${dt}_${variant}
dir=$base/runs_de/$name
rm -rf "$dir"; mkdir -p "$dir"
declare -A LOAD=( [02.001]=16269.9 [02.002]=6030.21 [02.003]=3596.19 [06.001]=11790.12 [06.002]=5804.5 [06.003]=3785.6 [12.001]=4475.1 )
case $emitter in
  r70o) hs=RADIATOR; load=${LOAD[${house%%.*}.001]}; entry=radiator;;
  r70) hs=RADIATOR; load=${LOAD[$house]}; entry=radiator;;
  r55) hs=LOW_TEMPERATURE_RADIATOR; load=${LOAD[$house]}; entry=radiator;;
  f35) hs=FLOORHEATING; load=${LOAD[$house]}; entry=floor;;
  *) echo "unknown emitter $emitter"; exit 2;;
esac
es=household_heatpump_building_sizer
code="DE.N.SFH.${house%%.*}.Gen.ReEx.001.${house##*.}"
case $variant in pvd*|pve*) wire=1;; *) wire=0;; esac
python - "$src/inputs/$es.energy_system.yaml" "$dir/$es.energy_system.yaml" "$code" "$hs" "$wire" <<'PY'
import sys, yaml
src, dst, code, hs, wire = sys.argv[1:]
d = yaml.safe_load(open(src))
c = d["components"]
c["Building"]["config"]["building_code"] = code
c["HeatDistributionController"].setdefault("config", {})["heating_system"] = hs
c["HeatDistributionSystem"]["inputs"].append("HeatingCurveController")
if wire == "1":
    c["L2EMSElectricityController"]["inputs"] += [
        {"input": "HeatPumpFullLoadElectricityInWatt", "from": "MoreAdvancedHeatPumpHPLibControllerSH.HeatPumpFullLoadElectricityInWatt"},
        {"input": "HeatPumpMinimumElectricityInWatt", "from": "MoreAdvancedHeatPumpHPLibControllerSH.HeatPumpMinimumElectricityInWatt"},
        {"input": "HeatPumpOwnDemandElectricityInWatt", "from": "MoreAdvancedHeatPumpHPLibControllerSH.OwnDemandElectricalPowerShInWatt"},
        {"input": "HeatPumpOwnDhwOn", "from": "HeatPumpControllerDHW.OwnDemandDhwOn"},
    ]
    c["MoreAdvancedHeatPumpHPLibControllerSH"]["inputs"] += [
        {"input": "PvElectricalPowerTargetInWatt", "from": "L2EMSElectricityController.HeatPumpPvPowerTargetInWatt"},
        {"input": "ElectricalPowerFullLoadShInWatt", "from": "MoreAdvancedHeatPumpHPLib.ElectricalPowerFullLoadShInWatt"},
        {"input": "ElectricalPowerMinimumShInWatt", "from": "MoreAdvancedHeatPumpHPLib.ElectricalPowerMinimumShInWatt"},
    ]
yaml.safe_dump(d, open(dst, "w"), sort_keys=False)
PY
cp $src/inputs/${period}_${dt}.simulation.yaml "$dir/sim.simulation.yaml"
unset EMITTER_MIX PVALVE_PREAIR PVALVE_LATCH PVALVE_TI Q1_VARIANT Q1_HEAT_ENTRY PVALVE_BAND PVALVE_ALPHA PVALVE_TOP PVALVE_HOLD EMITTER_LAW EMITTER_CURVE EMITTER_DESIGN_LOAD_W EMS_HYST_ON_W EMS_HYST_OFF_W EMS_MODE EMS_MARGIN_W EMS_E_HYST EMS_OWN_FREEZE
export EMITTER_DESIGN_LOAD_W=$load
export Q1_VARIANT=pv PVALVE_ALPHA=s PVALVE_HOLD=1e-4 PVALVE_BAND=2 PVALVE_TOP=0.5 Q1_HEAT_ENTRY=$entry PVALVE_LATCH=0
case $variant in
  pvnl) ;;
  pvlat) export PVALVE_LATCH=1;;
  pvd1) export EMS_MODE=d1;;
  pvd2) export EMS_MODE=d2 EMS_MARGIN_W=100;;
  pve) export EMS_MODE=e EMS_MARGIN_W=100 EMS_E_HYST=1;;
  pvenh) export EMS_MODE=e EMS_MARGIN_W=100 EMS_E_HYST=0;;
  pvef) export EMS_MODE=e EMS_MARGIN_W=100 EMS_E_HYST=1 EMS_OWN_FREEZE=1;;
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
