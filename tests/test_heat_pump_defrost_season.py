"""A full German test reference year of the air/water heat pump, at 60 s and 900 s.

The seasonal checks of step (c) of the heat-pump model rework: defrost heat is 4 to 7 % of the heat the machine
delivers, and the coarse-step model agrees with the fine-step model within 1 % of its yearly electricity. Every run's
own after-run rule checks the energy balance, so a defrost draw the buffer does not see fails the run itself.
"""

from pathlib import Path
from typing import Dict

import pandas as pd
import pytest
import yaml

from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.energy_system.executor import run_energy_system

pytestmark = pytest.mark.extendedbase


def heat_pump_energy_in_kilowatt_hour(frame: pd.DataFrame, field_name: str, seconds_per_timestep: int) -> float:
    """Return one heat pump output's energy over the run, in kWh."""
    column = next(
        col for col in frame.columns if col.startswith("MoreAdvancedHeatPumpHPLib - ") and col.split(" [")[0].endswith(field_name)
    )
    return float(frame[column].sum()) * seconds_per_timestep / 3.6e6


def test_a_full_year_of_the_try_meets_the_defrost_and_step_length_targets(tmp_path: Path) -> None:
    """The 900 s mode stays within 1 % of the 60 s mode's electricity and defrost heat is 4 to 7 % of the heat.

    Uses the recorded heat-pump twin on its German TRY for all of 2021, at 60 s and 900 s. The energy balance of each
    run closes by the run's own after-run rule, so a defrost draw the buffer does not see fails the run itself.
    """
    energy_system = Path(__file__).resolve().parents[1] / "energy_systems/household_heatpump_building_sizer.energy_system.yaml"
    electricity: Dict[int, float] = {}
    for seconds_per_timestep in (60, 900):
        directory = tmp_path / str(seconds_per_timestep)
        directory.mkdir()
        parameters = directory / "full_year.simulation.yaml"
        parameters.write_text(
            yaml.safe_dump(
                {
                    "start_date": "2021-01-01T00:00:00",
                    "end_date": "2022-01-01T00:00:00",
                    "seconds_per_timestep": seconds_per_timestep,
                    "country": "DE",
                    "logging_level": 2,
                    "post_processing_options": ["COMPUTE_KPIS"],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        built = run_energy_system(energy_system, parameters, result_directory=str(directory / "results"))
        frame = built.simulator.results_data_frame

        defrost_heat_in_kilowatt_hour = heat_pump_energy_in_kilowatt_hour(
            frame, MoreAdvancedHeatPumpHPLib.DefrostHeatFromCircuitInWatt, seconds_per_timestep
        )
        heat_in_kilowatt_hour = heat_pump_energy_in_kilowatt_hour(
            frame, MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH, seconds_per_timestep
        ) + heat_pump_energy_in_kilowatt_hour(frame, MoreAdvancedHeatPumpHPLib.ThermalOutputPowerDHW, seconds_per_timestep)
        assert 4.0 <= 100.0 * defrost_heat_in_kilowatt_hour / heat_in_kilowatt_hour <= 7.0
        cooling_draw_in_kilowatt_hour = heat_pump_energy_in_kilowatt_hour(
            frame, MoreAdvancedHeatPumpHPLib.ThermalPowerDrawnForCooling, seconds_per_timestep
        )
        assert cooling_draw_in_kilowatt_hour == 0.0
        electricity[seconds_per_timestep] = heat_pump_energy_in_kilowatt_hour(
            frame, MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotal, seconds_per_timestep
        )
        del built, frame
    assert abs(electricity[900] / electricity[60] - 1.0) <= 0.01
