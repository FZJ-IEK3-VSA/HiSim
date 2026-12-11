#!/bin/bash
# usage: make_twins.sh <out dir>   (run inside a HiSim checkout that has commit b8f352d14)
# Writes <out>/twin_rad_before/hp_rad.energy_system.yaml and <out>/twin_ltr_before/hp_ltr.energy_system.yaml: the twin
# household_heatpump_building_sizer of b8f352d14 without its schema comment, renamed, with the heat distribution
# controller's heating_system stated.
out=$1
for p in "rad RADIATOR hp_radiator" "ltr LOW_TEMPERATURE_RADIATOR hp_low_temperature_radiator"; do
  set -- $p
  mkdir -p "$out/twin_$1_before"
  git show b8f352d14:energy_systems/household_heatpump_building_sizer.energy_system.yaml | sed -e '1d' \
    -e "s/^name: household_heatpump_building_sizer\$/name: $3/" \
    -e "/^    class: hisim.components.heat_distribution_system.HeatDistributionController\$/{n;a\\    config:\\n      heating_system: $2
}" > "$out/twin_$1_before/hp_$1.energy_system.yaml"
done
