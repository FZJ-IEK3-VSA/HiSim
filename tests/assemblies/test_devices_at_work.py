"""Devices that stand still on the January day of the assembly tests, run in their composed house on a day that needs them."""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar, Dict, List

import pandas as pd
import pytest
import yaml

from hisim.energy_system.executor import run_energy_system
from tests.assemblies.helpers import Real

pytestmark = pytest.mark.assemblies


class OneDay:
    """The results of a composed house on one day of 2021, in steps of 15 minutes."""

    SECONDS_PER_TIMESTEP: ClassVar[int] = 900
    #: Watt per kilowatt times time steps per hour: divides a sum over the steps into kilowatt hours.
    WATT_STEPS_PER_KILOWATT_HOUR: ClassVar[float] = 1000.0 * 3600 / SECONDS_PER_TIMESTEP

    def __init__(self, composed_file: str, day: str, directory: Path) -> None:
        """Run the house from midnight to midnight; `day` is written as "2021-05-01"."""
        parameters: Dict[str, Any] = {
            "start_date": f"{day}T00:00:00", "end_date": f"{pd.Timestamp(day) + pd.Timedelta(days=1):%Y-%m-%dT%H:%M:%S}",
            "seconds_per_timestep": self.SECONDS_PER_TIMESTEP, "country": "DE", "logging_level": 3, "post_processing_options": [],
        }
        path = directory / "one_day.simulation.yaml"
        path.write_text(yaml.safe_dump(parameters), encoding="utf-8")
        built = run_energy_system(Real.ENERGY_SYSTEMS / composed_file, path, result_directory=str(directory / "results"))
        self.results: pd.DataFrame = built.simulator.results_data_frame

    def series(self, component: str, output: str) -> "pd.Series[float]":
        """Return one output of one component; the column is named "component - output [load type - unit]"."""
        columns: List[str] = [column for column in self.results.columns if column.startswith(f"{component} - {output} [")]
        assert len(columns) == 1, f"{component} has {len(columns)} outputs {output}"
        return self.results[columns[0]]

    def energy_in_kilowatt_hour(self, component: str, power_output: str) -> float:
        """Return the energy of an output in watt over the day."""
        return float(self.series(component, power_output).sum()) / self.WATT_STEPS_PER_KILOWATT_HOUR


def test_the_electric_car_charges_on_the_surplus_of_a_day_in_may(tmp_path: Path) -> None:
    """The parked car takes 16 kWh of the solar surplus, never more than it is offered, and is full in the evening."""
    day = OneDay("household_heatpump_car_building_sizer.composed.energy_system.yaml", "2021-05-01", tmp_path)

    offered = day.series("control-EMS", "DispatchTocar_L1EVChargeControl_ElectricityTargetFromEMS")
    charged = day.series("car-CarBattery", "AcBatteryChargingPower")
    assert day.energy_in_kilowatt_hour("car-CarBattery", "AcBatteryChargingPower") == pytest.approx(16.3, abs=1.0)
    assert (charged <= offered.clip(lower=0.0) + 1.0).all()
    assert day.series("car-CarBattery", "StateOfCharge").iloc[-1] > 0.9


def test_the_air_conditioner_cools_the_house_on_a_warm_day_in_july(tmp_path: Path) -> None:
    """The unit draws 15 kWh of heat from the house and holds the room near 25 °C; without it the room gets warmer than 28 °C."""
    day = OneDay("simple_air_conditioner_household_building_sizer.composed.energy_system.yaml", "2021-07-05", tmp_path)

    unit = "cooling-SimpleAirConditioner"
    assert day.energy_in_kilowatt_hour(unit, "HeatDrawnForCoolingInWatt") == pytest.approx(15.5, abs=2.0)
    assert day.energy_in_kilowatt_hour(unit, "ElectricalPowerConsumption") == pytest.approx(3.4, abs=0.5)
    assert day.series("Building", "TemperatureIndoorAir").max() < 26.5
