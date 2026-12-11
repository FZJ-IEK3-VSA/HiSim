"""Apply the throwaway prototype patch (design A of the spec) to the worktree; `git checkout -- hisim` reverts it.

Patch:
  1. the space-heating buffer publishes, at <= 600 s, its exact end temperature without the heat generator's circuit;
  2. the heat pump's space-heating controller runs the exact raising rule at every step length;
  3. the heat pump floors the actual ratio at its minimum output share while it heats at <= 600 s, also when its
     minimum running time keeps it on against the controller;
  4. the minimum running and idle times default to 600 s (the spec's recommended values).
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


patch(
    "hisim/components/simple_water_storage.py",
    """        start_temperature_in_celsius = self.state.mean_water_temperature_in_celsius
        node = hydronics.MixedNode.step(
            t0_c=start_temperature_in_celsius,
            inflows=self.circuit_inflows(stsv),
            ua_w_per_k=self.heat_loss_coefficient_in_watt_per_kelvin,
            t_amb_c=stsv.get_input_value(self.surrounding_temperature_channel),
            dt_s=self.seconds_per_timestep,
            heat_capacity_j_per_k=self.heat_capacity_in_joule_per_kelvin,
        )
        self.publish_node_step(
            stsv,
            start_temperature_in_celsius=start_temperature_in_celsius,
            circuit_temperature_in_celsius=node.t_mean_c,
            end_temperature_in_celsius=node.t_end_c,
            end_temperatures_without_circuit_in_celsius=(node.t_end_c, node.t_end_c, node.t_end_c),
""",
    """        start_temperature_in_celsius = self.state.mean_water_temperature_in_celsius
        inflows = self.circuit_inflows(stsv)
        t_amb_c = stsv.get_input_value(self.surrounding_temperature_channel)
        node = hydronics.MixedNode.step(
            t0_c=start_temperature_in_celsius,
            inflows=inflows,
            ua_w_per_k=self.heat_loss_coefficient_in_watt_per_kelvin,
            t_amb_c=t_amb_c,
            dt_s=self.seconds_per_timestep,
            heat_capacity_j_per_k=self.heat_capacity_in_joule_per_kelvin,
        )
        # PROTOTYPE: the exact end temperature without the primary generator's circuit, for its modulation rule
        without_primary = hydronics.MixedNode.step(
            t0_c=start_temperature_in_celsius,
            inflows=[hydronics.Inflow(0.0, 0.0), inflows[1], inflows[2]],
            ua_w_per_k=self.heat_loss_coefficient_in_watt_per_kelvin,
            t_amb_c=t_amb_c,
            dt_s=self.seconds_per_timestep,
            heat_capacity_j_per_k=self.heat_capacity_in_joule_per_kelvin,
        )
        self.publish_node_step(
            stsv,
            start_temperature_in_celsius=start_temperature_in_celsius,
            circuit_temperature_in_celsius=node.t_mean_c,
            end_temperature_in_celsius=node.t_end_c,
            end_temperatures_without_circuit_in_celsius=(without_primary.t_end_c, node.t_end_c, node.t_end_c),
""",
)

patch(
    "hisim/components/more_advanced_heat_pump/controller_space_heating.py",
    """            device_description="the heat pump's space-heating charge",
            target_output_name=self.TargetTemperatureShInCelsius,
        )
""",
    """            device_description="the heat pump's space-heating charge",
            target_output_name=self.TargetTemperatureShInCelsius,
        )
        self.space_heating_part_load.runs_part_load = True  # PROTOTYPE: the ratio is a power share at <= 600 s
""",
)

patch(
    "hisim/components/more_advanced_heat_pump/heat_pump.py",
    """        actual_ratio = self.space_heating_actual_ratio(stsv, on_off=on_off, on_off_space_heating=on_off_space_heating)
        operation = self.operation_in_mode(on_off, conditions, timers, space_heating_part_load_ratio=actual_ratio)
""",
    """        actual_ratio = self.space_heating_actual_ratio(stsv, on_off=on_off, on_off_space_heating=on_off_space_heating)
        if on_off == 1 and not self.my_simulation_parameters.runs_part_load():
            # PROTOTYPE: at <= 600 s the ratio is a power share; the machine modulates down to its minimum output
            self.heatpump.delta_t = self.NOMINAL_LIFT_IN_KELVIN
            full = self.hplib_result(
                conditions,
                return_temperature_in_celsius=conditions.space_heating_return_temperature_in_celsius,
                mode=1,
                operation_mode="heating_building",
                minimal_thermal_power_in_watt=self.minimum_thermal_output_power_in_watt,
            )
            floor = (
                min(1.0, self.minimum_thermal_output_power_in_watt / full.thermal_power_in_watt)
                if full.thermal_power_in_watt > 0.0
                else 1.0
            )
            commanded = self.space_heating_part_load_command.requested_ratio(stsv) if on_off_space_heating == 1 else 0.0
            actual_ratio = max(commanded, floor)
        operation = self.operation_in_mode(on_off, conditions, timers, space_heating_part_load_ratio=actual_ratio)
""",
)

patch(
    "hisim/components/more_advanced_heat_pump/heat_pump.py",
    "    minimum_running_time_in_seconds: Optional[int] = 3600\n",
    "    minimum_running_time_in_seconds: Optional[int] = 600\n",
)
patch(
    "hisim/components/more_advanced_heat_pump/heat_pump.py",
    "    minimum_idle_time_in_seconds: Optional[int] = 3600\n",
    "    minimum_idle_time_in_seconds: Optional[int] = 600\n",
)
print("patched")
