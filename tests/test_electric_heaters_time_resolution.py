"""Direct electric heating and the idealized heater hold the room at every step length, with the same heat as at 60 s.

Each heater warms one house, without residents, through the first two days of January. The rules on a run are on, so a
broken wire, a result that is not a number or an open energy balance fails the test as well.
"""

from pathlib import Path
from typing import ClassVar, Dict, NamedTuple, Tuple

import pytest
import yaml

from hisim.energy_system.executor import run_energy_system
from tests.time_resolution_tolerances import COARSE_STEP_ENERGY_RELATIVE_TOLERANCE

pytestmark = pytest.mark.extendedbase


class HeatedDays(NamedTuple):
    """What a run of a heater gives: the heat to the rooms and the room temperature."""

    #: The heat to the rooms over the run, in kWh.
    heat_in_kilowatt_hour: float
    #: The mean temperature of the room air, in °C.
    mean_room_temperature_in_celsius: float
    #: The lowest temperature of the room air, in °C.
    lowest_room_temperature_in_celsius: float


class HeaterRuns:
    """Two January days of a heater at one step length, each run once per test process."""

    #: The directory of the test's energy systems.
    SYSTEMS: ClassVar[Path] = Path(__file__).resolve().parent / "energy_systems"
    #: The heat output of the heater in each system.
    HEAT_OUTPUTS: ClassVar[Dict[str, str]] = {
        "direct_electric_controllers": "ElectricHeating - ThermalOutputShPower [",
        "idealized_electric_heater": "IdealizedElectricHeater - HeatingPowerDelivered [",
    }
    #: The runs so far, by system and step length.
    computed: ClassVar[Dict[Tuple[str, int], HeatedDays]] = {}

    @classmethod
    def run(cls, system: str, seconds_per_timestep: int, factory: pytest.TempPathFactory) -> HeatedDays:
        """Return the two days of ``system`` at a step length, simulated the first time it is asked for."""
        key = (system, seconds_per_timestep)
        if key not in cls.computed:
            cls.computed[key] = cls.simulate(system, seconds_per_timestep, factory.mktemp(f"{system}_{seconds_per_timestep}"))
        return cls.computed[key]

    @classmethod
    def simulate(cls, system: str, seconds_per_timestep: int, work: Path) -> HeatedDays:
        """Simulate the two days of ``system`` in the directory ``work``."""
        parameters = work / "days.simulation.yaml"
        parameters.write_text(
            yaml.safe_dump(
                {
                    "start_date": "2021-01-01T00:00:00",
                    "end_date": "2021-01-03T00:00:00",
                    "seconds_per_timestep": seconds_per_timestep,
                    "country": "DE",
                    "logging_level": 3,
                    "post_processing_options": [],
                }
            ),
            encoding="utf-8",
        )
        built = run_energy_system(cls.SYSTEMS / f"{system}.energy_system.yaml", parameters, result_directory=str(work / "results"))
        results = built.simulator.results_data_frame
        (heat,) = [name for name in results.columns if name.startswith(cls.HEAT_OUTPUTS[system])]
        (room,) = [name for name in results.columns if name.startswith("Building - TemperatureIndoorAir [")]
        return HeatedDays(
            heat_in_kilowatt_hour=float(results[heat].sum()) * seconds_per_timestep / 3.6e6,
            mean_room_temperature_in_celsius=float(results[room].mean()),
            lowest_room_temperature_in_celsius=float(results[room].min()),
        )


@pytest.mark.parametrize("seconds_per_timestep", [900, 3600])
@pytest.mark.parametrize("system", sorted(HeaterRuns.HEAT_OUTPUTS))
def test_the_heat_agrees_with_the_one_at_60_seconds(
    system: str, seconds_per_timestep: int, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Catches a controller whose heat depends on the step length."""
    reference = HeaterRuns.run(system, 60, tmp_path_factory)
    compared = HeaterRuns.run(system, seconds_per_timestep, tmp_path_factory)
    assert compared.heat_in_kilowatt_hour == pytest.approx(
        reference.heat_in_kilowatt_hour, rel=COARSE_STEP_ENERGY_RELATIVE_TOLERANCE
    )


@pytest.mark.parametrize("seconds_per_timestep", [60, 900, 3600])
@pytest.mark.parametrize("system", sorted(HeaterRuns.HEAT_OUTPUTS))
def test_the_room_follows_the_thermostat(system: str, seconds_per_timestep: int, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Catches a heater that heats too little, too much, or by the calculated demand instead of the room temperature.

    The thermostat opens the heater only below the set point of 20 °C, so the room is a little below it for some hours;
    a heater that delivers the calculated demand never lets it fall below 20 °C.
    """
    run = HeaterRuns.run(system, seconds_per_timestep, tmp_path_factory)
    assert run.mean_room_temperature_in_celsius == pytest.approx(20.0, abs=0.1)
    assert 19.5 <= run.lowest_room_temperature_in_celsius < 19.99
