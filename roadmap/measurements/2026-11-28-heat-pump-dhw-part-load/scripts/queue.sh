#!/bin/bash
R=WORK_DIR/hp-dhw-part-load/scripts/run.sh
(
 $R WORKTREE_BEFORE WORKTREE_BEFORE/energy_systems/household_heatpump_building_sizer.energy_system.yaml WORK_DIR/hp-dhw-part-load/systems/year_60s.simulation.yaml before_plain_60
 $R WORKTREE_BEFORE WORKTREE_BEFORE/energy_systems/household_heatpump_building_sizer.energy_system.yaml WORK_DIR/hp-dhw-part-load/systems/year_900s.simulation.yaml before_plain_900
 $R WORKTREE_BEFORE WORKTREE_BEFORE/energy_systems/household_heatpump_building_sizer.energy_system.yaml WORK_DIR/hp-dhw-part-load/systems/year_3600s.simulation.yaml before_plain_3600
 $R WORKTREE_AFTER WORKTREE_AFTER/energy_systems/household_heatpump_building_sizer.energy_system.yaml WORK_DIR/hp-dhw-part-load/systems/year_900s.simulation.yaml after_plain_900
 $R WORKTREE_AFTER WORKTREE_AFTER/energy_systems/household_heatpump_building_sizer.energy_system.yaml WORK_DIR/hp-dhw-part-load/systems/year_3600s.simulation.yaml after_plain_3600
) &
(
 $R WORKTREE_PLR WORK_DIR/stratified-substep/systems/hp_strat_fix60_plr.energy_system.yaml WORK_DIR/stratified-substep/params/year_900s.simulation.yaml plr_hp_strat_fix60_900 WORK_DIR/stratified-substep/results
 $R WORKTREE_PLR WORK_DIR/stratified-substep/systems/hp_strat_fix60_plr.energy_system.yaml WORK_DIR/stratified-substep/params/year_3600s.simulation.yaml plr_hp_strat_fix60_3600 WORK_DIR/stratified-substep/results
 $R WORKTREE_AFTER WORKTREE_AFTER/energy_systems/household_heatpump_solar_thermal_building_sizer.energy_system.yaml WORK_DIR/hp-dhw-part-load/systems/year_900s.simulation.yaml after_solar_900
 $R WORKTREE_AFTER WORKTREE_AFTER/energy_systems/household_heatpump_solar_thermal_building_sizer.energy_system.yaml WORK_DIR/hp-dhw-part-load/systems/year_3600s.simulation.yaml after_solar_3600
 $R WORKTREE_PLR WORK_DIR/stratified-substep/systems/hp_strat_fix60_plr.energy_system.yaml WORK_DIR/stratified-substep/params/year_60s.simulation.yaml plr_hp_strat_fix60_60 WORK_DIR/stratified-substep/results
) &
wait
echo ALLDONE
