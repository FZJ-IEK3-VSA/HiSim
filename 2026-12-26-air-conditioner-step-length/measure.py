"""Run one house and print what its air conditioner did.

    AIM=built PART_LOAD_ABOVE=600 python measure.py HOUSE START END SECONDS OUT

HOUSE is an energy-system file, START and END are dates (END is excluded), SECONDS is the step length and OUT a directory for
the run. AIM chooses the rule for steps above PART_LOAD_ABOVE seconds: `built` is the one of the base commit, `first` aims at the
set temperature minus half of the hysteresis at every load.
"""
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

from hisim import simulator
from hisim.components import air_conditioner
from hisim.energy_system.executor import run_energy_system

house, start, end, seconds_text, out = sys.argv[1:6]
seconds = int(seconds_text)
aim = os.environ.get("AIM", "built")
threshold = os.environ.get("PART_LOAD_ABOVE", "600")


def first_aim(*, excess_without_unit_in_kelvin, full_power_effect_in_kelvin, minimum_power_share, hysteresis_in_kelvin):
    """Return the signal and the ratio that end the step half of the hysteresis beyond the set temperature."""
    share = (excess_without_unit_in_kelvin + hysteresis_in_kelvin / 2.0) / full_power_effect_in_kelvin
    if share <= 0.0:
        return 0.0, 0.0
    return air_conditioner.StartOfStepPartLoadRule.signal_and_ratio(landing_signal_step=share, minimal_signal=minimum_power_share)


if aim == "first":
    air_conditioner.AirConditionerController.part_load_signal_and_ratio = staticmethod(first_aim)

forced_steps = [0]
original_step = simulator.Simulator.process_one_timestep


def counting_step(self, timestep, previous):
    """Run a step and count it if it was forced to converge."""
    result = original_step(self, timestep, previous)
    forced_steps[0] += bool(result[2])
    return result


simulator.Simulator.process_one_timestep = counting_step

folder = Path(out)
folder.mkdir(parents=True, exist_ok=True)
parameters = folder / "p.simulation.yaml"
parameters.write_text(
    f"start_date: '{start}T00:00:00'\nend_date: '{end}T00:00:00'\nseconds_per_timestep: {seconds}\ncountry: DE\n"
    f"logging_level: 1\npost_processing_options: []\npart_load_above_seconds: {threshold}\n"
)
started = time.time()
data = run_energy_system(house, str(parameters), str(folder / "r")).simulator.results_data_frame
wall_in_seconds = time.time() - started


def column(text):
    """Return the one result column whose name holds a text."""
    names = [name for name in data.columns if text in name]
    assert len(names) == 1, (text, names)
    return data[names[0]].to_numpy(float)


cooling, heating = column("AirConditioner - HeatDrawnForCoolingInWatt ["), column("AirConditioner - HeatDeliveredInWatt [")
electricity, air = column("AirConditioner - ElectricalPowerConsumption ["), column("Building - TemperatureIndoorAir [")
in_season = column("HeatingSeason [") > 0.5
kwh, hours = seconds / 3.6e6, seconds / 3600.0


def direction(heat):
    """Return kWh of heat, kWh of electricity, starts and the air temperature weighted with the heat."""
    on = (heat > 0.0).astype(int)
    mean_air = round(float(np.average(air, weights=heat)), 2) if heat.any() else None
    return round(heat.sum() * kwh, 2), round(electricity[on > 0].sum() * kwh, 3), int((np.diff(on, prepend=0) > 0).sum()), mean_air


print("RESULT " + json.dumps({
    "house": Path(house).name.split(".energy")[0], "start": start, "end": end, "seconds": seconds, "aim": aim, "part_load_above": threshold,
    "cooling_kwh_electricity_kwh_starts_air": direction(cooling), "heating_kwh_electricity_kwh_starts_air": direction(heating),
    "hours_above_24_5_out_of_season": round(((air > 24.5) & ~in_season).sum() * hours, 1),
    "hours_below_19_5_in_season": round(((air < 19.5) & in_season).sum() * hours, 1),
    "forced_steps": forced_steps[0], "wall_s": round(wall_in_seconds),
}))
