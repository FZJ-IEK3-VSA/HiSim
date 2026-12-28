"""Devices that stand still on a day in January, run in their composed house on a day that needs them."""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional

import pandas as pd
import pytest
import yaml

from hisim.components.air_conditioner_rating import TypicalSplitUnits
from hisim.energy_system.executor import run_energy_system
from tests.assemblies.helpers import Real
from tests.assemblies.isolation import one_day

pytestmark = pytest.mark.assemblies


class OneDay:
    """The results of a composed house on one day of 2021, in steps of 15 minutes."""

    SECONDS_PER_TIMESTEP: ClassVar[int] = 900
    #: Watt per kilowatt times time steps per hour: divides a sum over the steps into kilowatt hours.
    WATT_STEPS_PER_KILOWATT_HOUR: ClassVar[float] = 1000.0 * 3600 / SECONDS_PER_TIMESTEP

    def __init__(self, composed_file: str, day: str, directory: Path, parameters_by_import: Optional[Mapping[str, Mapping[str, Any]]] = None) -> None:
        """Run the house from midnight to midnight.

        Args:
            composed_file: The house's file in ``energy_systems/``.
            day: The day, written as "2021-05-01".
            directory: Where the run writes.
            parameters_by_import: The assembly parameters that differ from the file, by the name of the import.
        """
        document: Dict[str, Any] = yaml.safe_load((Real.ENERGY_SYSTEMS / composed_file).read_text(encoding="utf-8"))
        for name, assembly_parameters in (parameters_by_import or {}).items():
            document["imports"][name]["parameters"] = {**document["imports"][name].get("parameters", {}), **assembly_parameters}
        house = directory / composed_file
        house.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
        parameters: Dict[str, Any] = {
            **one_day(datetime.date.fromisoformat(day)),
            "seconds_per_timestep": self.SECONDS_PER_TIMESTEP, "logging_level": 3, "post_processing_options": [],
        }
        path = directory / "one_day.simulation.yaml"
        path.write_text(yaml.safe_dump(parameters), encoding="utf-8")
        built = run_energy_system(house, path, result_directory=str(directory / "results"))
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


def test_an_air_conditioner_that_only_runs_at_full_power_draws_more_electricity_on_a_warm_day_in_july(tmp_path: Path) -> None:
    """A unit that can go down to 70 % of its power cools the same with less electricity than one that cannot.

    Catches the smallest power share of the assembly not reaching the unit. The sweep of its contract cannot, since the
    heat drawn from the rooms does not depend on that share.

    The typical unit of this size is 5.9 % more efficient at its smallest power than at full power. One that always ran at
    its smallest power would save all of that, one that always ran at full power nothing. This house needs both in turn:
    it saves 2.0 % (3.93 instead of 4.01 kWh).
    """
    advantage_at_smallest_power = TypicalSplitUnits.COOLING_EFFICIENCY_RATIO_AT_MINIMUM_POWER[0].median
    unit = "cooling-AirConditioner"
    drawn, electricity = [], []
    for minimum_power_share in (0.7, 1.0):
        directory = tmp_path / str(minimum_power_share)
        directory.mkdir()
        day = OneDay(
            "air_conditioner_household_building_sizer.composed.energy_system.yaml", "2021-07-05", directory,
            {"cooling": {"minimum_power_share": minimum_power_share}},
        )
        drawn.append(day.energy_in_kilowatt_hour(unit, "HeatDrawnForCoolingInWatt"))
        electricity.append(day.energy_in_kilowatt_hour(unit, "ElectricalPowerConsumption"))

    assert drawn[1] == pytest.approx(drawn[0], rel=1e-6)
    assert 1.01 < electricity[1] / electricity[0] < advantage_at_smallest_power


def test_the_air_conditioner_cools_the_house_on_a_warm_day_in_july(tmp_path: Path) -> None:
    """The unit draws 20 kWh of heat from the house, sun on walls and roof included, and holds the room near 25 °C; without it the room gets warmer than 28 °C."""
    day = OneDay("air_conditioner_household_building_sizer.composed.energy_system.yaml", "2021-07-05", tmp_path)

    unit = "cooling-AirConditioner"
    assert day.energy_in_kilowatt_hour(unit, "HeatDrawnForCoolingInWatt") == pytest.approx(20.2, abs=2.0)
    assert day.energy_in_kilowatt_hour(unit, "ElectricalPowerConsumption") == pytest.approx(4.0, abs=0.6)
    assert day.series("Building", "TemperatureIndoorAir").max() < 26.5


def test_a_more_efficient_air_conditioner_draws_less_electricity_on_a_warm_day_in_july(tmp_path: Path) -> None:
    """Twice the rated efficiency halves the electricity for the same cooling.

    The contract of the assembly cannot test this: it sweeps numbers, and the efficiency stands in a list of rating points.
    """
    unit = "cooling-AirConditioner"
    drawn, electricity = [], []
    for efficiency in (3.75, 7.5):
        directory = tmp_path / str(efficiency)
        directory.mkdir()
        day = OneDay(
            "air_conditioner_household_building_sizer.composed.energy_system.yaml", "2021-07-05", directory,
            {"cooling": {"cooling_points": [{"outdoor_temperature_in_celsius": 35.0, "capacity_in_watt": 2000.0, "efficiency": efficiency}]}},
        )
        drawn.append(day.energy_in_kilowatt_hour(unit, "HeatDrawnForCoolingInWatt"))
        electricity.append(day.energy_in_kilowatt_hour(unit, "ElectricalPowerConsumption"))

    assert drawn[0] > 10.0, "the unit has to run for the comparison to say anything"
    assert drawn[1] == pytest.approx(drawn[0], rel=1e-6)
    assert electricity[1] == pytest.approx(electricity[0] / 2, rel=1e-6)
