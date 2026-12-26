"""Run the air conditioner house with one of four controllers and compare what happens in each step."""
import sys, json, time
from pathlib import Path
import numpy as np
from hisim.components import simple_air_conditioner as ac
from hisim import simulator as sim
from hisim.energy_system.executor import run_energy_system
variant, start, end, seconds, out = sys.argv[1:6]
C, D = ac.SimpleAirConditionerController, ac.SimpleAirConditioner
original_device = D.i_simulate
def publish(self, stsv, on):
    self.state.state = int(on); stsv.set_output_value(self.operation_modulating_signal_channel, -1.0 if on else 0.0)
def decide(self, temperature, on):
    c = self.config
    return True if temperature > c.setpoint_temperature_c + c.deadband_k else False if temperature < c.setpoint_temperature_c - c.deadband_k else on
def start_of_step(self, timestep, stsv, force):          # the pull request
    before = getattr(self.previous_state, "sample", None)
    on = bool(self.previous_state.state) if before is None else decide(self, before, bool(self.previous_state.state))
    publish(self, stsv, on); self.state.sample = stsv.get_input_value(self.indoor_air_temperature_channel)
def held(self, timestep, stsv, force):                   # decide in the step; when forced keep the last signal, and keep it as state too
    on = stsv.values[self.operation_modulating_signal_channel.global_index] < 0 if force else decide(self, stsv.get_input_value(self.indoor_air_temperature_channel), bool(self.previous_state.state))
    publish(self, stsv, on)
def remembered(self, timestep, stsv, force):             # the band also holds what the pass before decided
    on = stsv.values[self.operation_modulating_signal_channel.global_index] < 0
    publish(self, stsv, on if force else decide(self, stsv.get_input_value(self.indoor_air_temperature_channel), on))
def modulating(self, timestep, stsv, force):             # smooth power: the last step's share, corrected by this step's deviation
    channel = self.operation_modulating_signal_channel
    share = -stsv.values[channel.global_index]
    if not force:
        deviation = stsv.get_input_value(self.indoor_air_temperature_channel) - self.config.setpoint_temperature_c
        share = min(1.0, max(0.0, self.previous_state.state + GAIN * int(seconds) / 60 * deviation)) if False else min(1.0, max(0.0, self.previous_state.state + GAIN * deviation))
    self.state.state = share; stsv.set_output_value(channel, -share)
def timed(self, timestep, stsv, force):                  # as "held", but it runs 30 min and rests 15 min at least
    on, since = bool(self.previous_state.state), getattr(self.previous_state, "since", 1e9)
    if force: new = stsv.values[self.operation_modulating_signal_channel.global_index] < 0
    elif since * int(seconds) < (1800 if on else 900): new = on
    else: new = decide(self, stsv.get_input_value(self.indoor_air_temperature_channel), on)
    publish(self, stsv, new); self.state.since = 1 if new != on else since + 1
def solved(self, timestep, stsv, force):                 # the part-load rule: the share that ends the step at the set point
    channel = self.operation_modulating_signal_channel; share = -stsv.values[channel.global_index]
    if not force:
        now = stsv.get_input_value(self.indoor_air_temperature_channel); without = now + FULL_POWER_COOLS_BY * share
        aim = self.config.setpoint_temperature_c + AIM + 0.025
        if not 0.0 <= now - aim + 0.025 <= 0.05 or share == 0.0:
            share = min(1.0, max(0.0, (without - aim) / FULL_POWER_COOLS_BY))
    self.state.state = share; stsv.set_output_value(channel, -share)
FULL_POWER_COOLS_BY = 1.66   # kelvin, read off the runs; the building would publish the temperature without the unit
import os
MIN, RUN, IDLE, HYST, RAMP, AIM = (float(os.environ.get(k, d)) for k, d in (("MIN", .65), ("RUN", 1800), ("IDLE", 900), ("HYST", 1.0), ("RAMP", 1800), ("AIM", 0.0)))
AIR = {"per_watt": 0.00083}                                               # what the building would publish: this step's air without the unit and with it at full power
def air_without_unit(self, stsv):
    """The room's air without the unit and the kelvins its full power takes off, from the building's own equations."""
    now, share = stsv.get_input_value(self.indoor_air_temperature_channel), -stsv.values[self.operation_modulating_signal_channel.global_index]
    per_watt = AIR["per_watt"]; heat = stsv.values[found_device().heat_drawn_for_cooling_channel.global_index]
    full = found_device().config.nominal_cooling_power_w if hasattr(found_device().config, "nominal_cooling_power_w") else 2000.0
    return now + per_watt * heat, per_watt * full
DEVICE = []
def found_device(): return DEVICE[0]
def real(self, timestep, stsv, force):                   # the reference: minimum power, ramp, minimum run and idle time, on this step's air
    before, channel = self.previous_state, self.operation_modulating_signal_channel; dt = int(seconds)
    share, since = float(before.state), getattr(before, "since", 1e9)
    if force: new = -stsv.values[channel.global_index]
    else:
        without, full = air_without_unit(self, stsv); aim = self.config.setpoint_temperature_c
        if share == 0: new = MIN if since * dt >= IDLE and without > aim + UP else 0.0
        elif since * dt >= RUN and share <= MIN and without - full * MIN < aim - HYST: new = 0.0
        else:                                            # the ramp follows the air at the power it ends with, solved instead of iterated
            gain = dt / RAMP; new = min(1.0, max(MIN, (share + gain * (without - aim)) / (1.0 + gain * full)))
    self.state.state = new; self.state.since = 1 if (new > 0) != (share > 0) else since + 1; stsv.set_output_value(channel, -new)
UP = float(os.environ.get("UP", 0.0))
GAIN = 0.2
if variant != "main":
    C.i_simulate = {"pr": start_of_step, "held": held, "remembered": remembered, "modulating": modulating, "timed": timed, "solved": solved, "real": real}[variant]
    if variant in ("timed", "real"):
        def clone(self):
            new = ac.SimpleAirConditionerControllerState(self.state); new.since = getattr(self, "since", 1e9); return new
        ac.SimpleAirConditionerControllerState.clone = clone
    if variant == "pr":
        def clone(self):
            new = ac.SimpleAirConditionerControllerState(self.state); new.sample = getattr(self, "sample", None); return new
        ac.SimpleAirConditionerControllerState.clone = clone
    else:                                                # the device is physics and goes on calculating in forced passes
        D.i_simulate = lambda self, timestep, stsv, force: original_device(self, timestep, stsv, False)
def remember_device(self): DEVICE.append(self)
D.i_prepare_simulation = remember_device
from hisim.components.building import building as bd
crank = bd.Building.calc_crank_nicolson
def crank_with_slope(self, **kw):
    result = crank(self, **kw)
    if AIR.get("vent") != kw["ventilation_conductance_in_watt_per_kelvin"]:
        warmer = crank(self, **{**kw, "thermal_power_delivered_in_watt": kw["thermal_power_delivered_in_watt"] + 1000.0})
        AIR["per_watt"], AIR["vent"] = (warmer[2] - result[2]) / 1000.0, kw["ventilation_conductance_in_watt_per_kelvin"]
    return result
bd.Building.calc_crank_nicolson = crank_with_slope
rows = []; step = sim.Simulator.process_one_timestep; found = {}
def record(self, timestep, previous):
    result = step(self, timestep, previous); stsv, passes, forced = result
    if not found:
        for w in self.wrapped_components:
            c = w.my_component
            if isinstance(c, C): found["c"] = c
            if isinstance(c, D): found["d"] = c
    c, d = found["c"], found["d"]; v = lambda ch: stsv.values[ch.global_index]
    rows.append((passes, forced, stsv.get_input_value(c.indoor_air_temperature_channel), v(c.operation_modulating_signal_channel) < 0, c.state.state,
                 v(d.heat_drawn_for_cooling_channel), v(d.electrical_power_consumption_channel), stsv.get_input_value(d.t_out_channel)))
    return result
sim.Simulator.process_one_timestep = record
folder = Path(out); folder.mkdir(parents=True, exist_ok=True); p = folder / "p.simulation.yaml"
p.write_text(f'start_date: "{start}T00:00:00"\nend_date: "{end}T00:00:00"\nseconds_per_timestep: {seconds}\ncountry: "DE"\nlogging_level: 1\npost_processing_options: []\n')
t = time.time(); run_energy_system(str(Path(__file__).parent / "house.energy_system.yaml"), str(p), str(folder / "r"))
a = np.array(rows, dtype=float); h = int(seconds) / 3600; np.save(folder / "rows.npy", a)
on = a[:, 3] > 0; cool, power = a[:, 5].sum() * h / 1e3, a[:, 6].sum() * h / 1e3
print(json.dumps(dict(variant=variant, seconds=int(seconds), cooling_kwh=round(cool, 1), electricity_kwh=round(power, 2), eer=round(cool / power, 3) if power else None,
  forced_steps=int(a[:, 1].sum()), passes_per_step=round(a[:, 0].mean(), 2), starts=int((np.diff(on.astype(int)) > 0).sum()), hours_on=round(on.sum() * h, 1),
  state_differs_from_signal=int((on != (a[:, 4] > 0)).sum()), device_differs_from_signal=int((on != (a[:, 5] > 0)).sum()),
  outdoor_while_on=round(a[on, 7].mean(), 2) if on.any() else None, indoor_while_on=round(a[on, 2].mean(), 2) if on.any() else None, hottest=round(a[:, 2].max(), 2),
  share_below_23=round(float((a[on, 2] < 23).mean()), 2) if on.any() else None, mean_air_while_on=round(float(np.average(a[:, 2], weights=np.maximum(a[:, 5], 1e-9))), 2), hours_above_24_5=round((a[:, 2] > 24.5).sum() * h, 1), run_seconds=round(time.time() - t))))
