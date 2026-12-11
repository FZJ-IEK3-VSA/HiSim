"""Apply the throwaway prototype patch of design C to the worktree; `git checkout -- hisim` reverts it.

Patch:
  1. the parallel-buffer arrangement runs the fixed-flow law too: the heat pump reads its space-heating set point
     (wired by default from its controller's target output), holds its outlet at it over the nominal flow with the lift
     no longer capped at 5 K, floored at the minimum output; hplib's capacity is evaluated at that outlet and cached per
     outlet;
  2. the minimum running and idle times default to 600 s.
The nominal flow and the minimum output are set in the energy-system copies (0.3723 kg/s, 1945 W).
"""
import sys
from pathlib import Path

ROOT = Path(sys.argv[1])


def patch(path: str, old: str, new: str) -> None:
    file = ROOT / path
    text = file.read_text()
    if text.count(old) != 1:
        raise SystemExit(f"{path}: expected exactly one occurrence, found {text.count(old)}")
    file.write_text(text.replace(old, new))


HP = "hisim/components/more_advanced_heat_pump/heat_pump.py"

# 1a. the set-point input exists in every arrangement
patch(
    HP,
    """        if (
            self.position_hot_water_storage_in_system
            in [
                PositionHotWaterStorageInSystemSetup.SERIES,
                PositionHotWaterStorageInSystemSetup.NO_STORAGE,
            ]
            or self.passive_cooling_with_brine
        ):
            self.set_temperature_hp_space_heating: ComponentInput = self.add_input(
""",
    """        if True:  # PROTOTYPE C: the set point is read in every arrangement
            self.set_temperature_hp_space_heating: ComponentInput = self.add_input(
""",
)
# 1b. the controller's target feeds it by default
patch(
    HP,
    """        connections.append(
            ComponentConnection(
                MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh,
                hpc_classname,
                MoreAdvancedHeatPumpHPLibControllerSpaceHeating.RequestedPartLoadRatioSh,
            )
        )
        return connections
""",
    """        connections.append(
            ComponentConnection(
                MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh,
                hpc_classname,
                MoreAdvancedHeatPumpHPLibControllerSpaceHeating.RequestedPartLoadRatioSh,
            )
        )
        connections.append(  # PROTOTYPE C
            ComponentConnection(
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH,
                hpc_classname,
                MoreAdvancedHeatPumpHPLibControllerSpaceHeating.TargetTemperatureShInCelsius,
            )
        )
        return connections
""",
)
# 1c. step conditions read it in every arrangement
patch(
    HP,
    """        reads_space_heating_set_temperature = (
            self.position_hot_water_storage_in_system
            in [
                PositionHotWaterStorageInSystemSetup.SERIES,
                PositionHotWaterStorageInSystemSetup.NO_STORAGE,
            ]
            or self.passive_cooling_with_brine
        )
""",
    """        reads_space_heating_set_temperature = True  # PROTOTYPE C
""",
)
# 1d. space heating always runs the fixed-flow law
patch(
    HP,
    """        if self.position_hot_water_storage_in_system == PositionHotWaterStorageInSystemSetup.PARALLEL:
            return self.space_heating_at_hplib_flow(conditions, part_load_ratio=part_load_ratio)
        return self.space_heating_at_fixed_flow(conditions, timers, part_load_ratio=part_load_ratio)
""",
    """        return self.space_heating_at_fixed_flow(conditions, timers, part_load_ratio=part_load_ratio)  # PROTOTYPE C
""",
)
# 1e. the lift is the whole way to the set point, and hplib's capacity is cached per outlet
patch(
    HP,
    """        self.heatpump.delta_t = min(
            conditions.space_heating_set_temperature_in_celsius - return_in_celsius, self.NOMINAL_LIFT_IN_KELVIN
        )
        if self.heatpump.delta_t == 0:
            self.heatpump.delta_t = self.VANISHING_LIFT_IN_KELVIN
        results = self.hplib_result(
            conditions,
            return_temperature_in_celsius=return_in_celsius,
            mode=1,
            operation_mode="heating_building",
            minimal_thermal_power_in_watt=self.minimum_thermal_output_power_in_watt,
        )
""",
    """        self.heatpump.delta_t = conditions.space_heating_set_temperature_in_celsius - return_in_celsius  # PROTOTYPE C
        if self.heatpump.delta_t <= 0:
            self.heatpump.delta_t = self.VANISHING_LIFT_IN_KELVIN
        results = self.hplib_result(
            conditions,
            return_temperature_in_celsius=return_in_celsius,
            mode=1,
            operation_mode=f"heating_building_lift_{round(self.heatpump.delta_t, 1)}",
            minimal_thermal_power_in_watt=self.minimum_thermal_output_power_in_watt,
        )
""",
)
# 2. the minimum times
patch(HP, "    minimum_running_time_in_seconds: Optional[int] = 3600\n", "    minimum_running_time_in_seconds: Optional[int] = 600\n")
patch(HP, "    minimum_idle_time_in_seconds: Optional[int] = 3600\n", "    minimum_idle_time_in_seconds: Optional[int] = 600\n")
print("patched C")
