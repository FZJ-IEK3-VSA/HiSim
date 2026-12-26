"""A cooled or heated week with an air conditioner needs the same energy at 900 s and 3600 s as at 60 s.

At 60 s the unit runs with a ramp and minimum run and idle times; above 600 s its controller calculates which part of the step it
runs instead. The weeks are ones in which a rule for long steps that aims at the wrong air temperature deviates by up to 7 %.
"""

from pathlib import Path
from typing import Any, ClassVar, Dict, NamedTuple

import pytest
import yaml

from hisim.calculation_scope import CalculationScope
from hisim.components.air_conditioner import AirConditioner
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system
from tests.time_resolution_tolerances import COARSE_STEP_ENERGY_RELATIVE_TOLERANCE, RELAXED_TOLERANCES


class Week(NamedTuple):
    """One week of one house, and how closely long steps must agree with 60 s there."""

    file_name: str
    start_date: str
    end_date: str
    #: The output that carries the heat the unit moves in this week.
    heat_output: str
    relative_tolerance: float


class WeekRun:
    """The energies of one week at one step length."""

    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]
    #: The step length every other one is compared with, in s.
    REFERENCE_SECONDS: ClassVar[int] = 60
    LONG_STEPS_IN_SECONDS: ClassVar[tuple[int, ...]] = (900, 3600)
    #: A 3.5 kW unit, whose smallest power is 37 % of it; the house in Aachen has one of 2 kW otherwise.
    COOLING_POINT: ClassVar[Dict[str, float]] = {"outdoor_temperature_in_celsius": 35.0, "capacity_in_watt": 3500.0, "efficiency": 3.27}
    WEEKS: ClassVar[Dict[str, Week]] = {
        "cooling in Seville": Week(
            "air_conditioned_house.energy_system.yaml", "2021-07-05", "2021-07-12", AirConditioner.HeatDrawnForCoolingInWatt,
            COARSE_STEP_ENERGY_RELATIVE_TOLERANCE,
        ),
        "heating in Seville": Week(
            "air_conditioned_house.energy_system.yaml", "2021-01-04", "2021-01-11", AirConditioner.HeatDeliveredInWatt,
            COARSE_STEP_ENERGY_RELATIVE_TOLERANCE,
        ),
        "cooling in Aachen": Week(
            "air_conditioner_household_building_sizer.composed.energy_system.yaml", "2021-08-02", "2021-08-09",
            AirConditioner.HeatDrawnForCoolingInWatt, RELAXED_TOLERANCES["air_conditioner_energies"].tolerance,
        ),
    }

    @classmethod
    def energies_in_kwh(cls, week: Week, seconds_per_timestep: int, work: Path) -> Dict[str, float]:
        """Return the heat the unit moves in the week and the electricity it draws, both in kWh.

        Args:
            week: The house and the days.
            seconds_per_timestep: The step length, in s.
            work: An empty directory for the files of the run.
        """
        model = yaml.safe_load((cls.ROOT / "energy_systems" / week.file_name).read_text(encoding="utf-8"))
        # the profile that lies in the repository, so that no load profile has to be calculated
        model["components"]["Household"].setdefault("config", {})["data_acquisition_mode"] = "USE_PREDEFINED_PROFILE"
        if "cooling" in model.get("imports", {}):
            model["imports"]["cooling"]["parameters"] = {"cooling_points": [dict(cls.COOLING_POINT)]}
        work.mkdir()
        energy_system = work / week.file_name
        energy_system.write_text(yaml.safe_dump(model, sort_keys=False), encoding="utf-8")
        parameters: Dict[str, Any] = {
            "start_date": f"{week.start_date}T00:00:00",
            "end_date": f"{week.end_date}T00:00:00",
            "seconds_per_timestep": seconds_per_timestep,
            "country": "DE",
            "logging_level": 3,
            "post_processing_options": [],
        }
        parameters_path = work / "week.simulation.yaml"
        parameters_path.write_text(yaml.safe_dump(parameters), encoding="utf-8")
        results_directory = work / "results"
        with CalculationScope.open(label=str(energy_system), run_directory=str(results_directory)):
            simulation_parameters = SimulationParametersReader.read(parameters_path)
            simulation_parameters.result_directory = str(results_directory)
            simulator = build_energy_system(energy_system, simulation_parameters).simulator
            simulator.run_all_timesteps()
            results = simulator.results_data_frame
        columns = {
            name: next(column for column in results.columns if "AirConditioner - " in column and f"- {name} [" in column)
            for name in (week.heat_output, AirConditioner.ElectricalPowerConsumption)
        }
        return {name: float(results[column].sum()) * seconds_per_timestep / 3.6e6 for name, column in columns.items()}


@pytest.mark.base
@pytest.mark.parametrize("name", WeekRun.WEEKS)
def test_long_steps_need_the_energy_of_one_minute_steps(name: str, tmp_path: Path) -> None:
    """The heat moved and the electricity of a week agree, within 1 % in the example house and 3 % in the one in Aachen."""
    week = WeekRun.WEEKS[name]
    reference = WeekRun.energies_in_kwh(week, WeekRun.REFERENCE_SECONDS, tmp_path / "reference")
    assert reference[week.heat_output] > 20.0  # with little heat a single run of the unit would decide the comparison
    for seconds in WeekRun.LONG_STEPS_IN_SECONDS:
        assert WeekRun.energies_in_kwh(week, seconds, tmp_path / str(seconds)) == pytest.approx(reference, rel=week.relative_tolerance), seconds
