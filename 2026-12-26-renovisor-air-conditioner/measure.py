"""Translate one RenoVisor house with an air conditioner, simulate May to September 2019 and print what the unit did.

    python measure.py CASE SECONDS OUT

CASE is `<house>_<unit>`: `nl` is the Dutch terraced house of tests/renovisor/test_cooling_load.py (110 m2, 25 °C), `ie` the
contract's worked example (24 °C); the units are the keys of UNITS, each the options of an `air_conditioners` occurrence.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np

from hisim import simulator
from hisim.energy_system.executor import run_energy_system
from tests.renovisor.test_air_conditioning import Units
from tests.renovisor.test_cooling_load import Dutch
from tests.renovisor.test_translate import translate

P = Units.point
UNITS = {
    "off": None,
    "none": {"type_of_system": "split"},
    "one": {"type_of_system": "split", "cooling_rating_points": [P(35, 3.2, 3500)]},
    "full": {"type_of_system": "split", "cooling_rating_points": [P(23, 5.45, 4200), P(30, 4.9, 3780), P(35, 4.0, 3500)]},
    "eu25": {"type_of_system": "split", "cooling_rating_points": [P(20, 20.3, 1100), P(25, 12.7, 1100), P(30, 8.0, 1800), P(35, 5.15, 2500)]},
    "eu35": {"type_of_system": "split", "cooling_rating_points": [P(20, 19.0, 1500), P(25, 11.5, 1650), P(30, 7.5, 2580), P(35, 4.3, 3500)]},
    "eu25at35only": {"type_of_system": "split", "cooling_rating_points": [P(35, 5.15, 2500)]},
    "eu35at35only": {"type_of_system": "split", "cooling_rating_points": [P(35, 4.3, 3500)]},
    "vrf": {"type_of_system": "vrf", "cooling_rating_points": [P(35, 3.2, 12000)]},
}
case, seconds_text, out = sys.argv[1:4]
seconds = int(seconds_text)
place, unit = case.split("_")
document = Dutch.house(UNITS[unit]) if place == "nl" else Units.house(UNITS[unit], {Units.SET_POINTS: {"cooling_setpoint_in_celsius": 24}})
folder = Path(out)
folder.mkdir(parents=True, exist_ok=True)
system = translate(document)
house = folder / system.file_name
house.write_text(system.yaml_text, encoding="utf-8")
parameters = folder / "p.simulation.yaml"
parameters.write_text(
    f"start_date: '2019-05-01T00:00:00'\nend_date: '2019-10-01T00:00:00'\nseconds_per_timestep: {seconds}\ncountry: NL\n"
    "logging_level: 1\npost_processing_options: []\n"
)
forced_steps = [0]
original_step = simulator.Simulator.process_one_timestep


def counting_step(self, timestep, previous):
    """Run a step and count it if it was forced to converge."""
    result = original_step(self, timestep, previous)
    forced_steps[0] += bool(result[2])
    return result


simulator.Simulator.process_one_timestep = counting_step
started = time.time()
data = run_energy_system(house, parameters, result_directory=str(folder / "r")).simulator.results_data_frame
result = {"case": case, "seconds": seconds, "forced_steps": forced_steps[0], "wall_s": round(time.time() - started)}
if unit != "off":

    def column(component, output):
        """Return the column of one output."""
        names = [name for name in data.columns if name.startswith(f"{component} - {output} [")]
        assert len(names) == 1, (component, output, names)
        return data[names[0]].to_numpy(float)

    cooling, electricity = column(Units.UNIT, "HeatDrawnForCoolingInWatt"), column(Units.UNIT, "ElectricalPowerConsumption")
    air = column("Building", "TemperatureIndoorAir")
    out_of_season = data[[name for name in data.columns if "HeatingSeason" in name][0]].to_numpy(float) < 0.5
    set_temperature_in_celsius = 25.0 if place == "nl" else 24.0
    result.update({
        "cooling_kwh": round(cooling.sum() * seconds / 3.6e6, 1),
        "electricity_kwh": round(electricity.sum() * seconds / 3.6e6, 2),
        "starts": int((np.diff((cooling > 0.0).astype(int), prepend=0) > 0).sum()),
        "hours_too_warm": round(((air > set_temperature_in_celsius + 0.5) & out_of_season).sum() * seconds / 3600.0, 1),
        "hours_running": round((cooling > 0.0).sum() * seconds / 3600.0),
        "mean_power_while_running_w": round(float(cooling[cooling > 0.0].mean())),
    })
print("RESULT " + json.dumps(result))
