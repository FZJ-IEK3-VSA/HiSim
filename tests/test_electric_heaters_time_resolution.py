"""Direct electric heating and the idealized heater hold the room at every step length, with the same heat as at 60 s.

Each heater warms one house, without residents, through the first two days of January, and the idealized heater also
cools the house through two days of July. The rules on a run are on, so a broken wire, a result that is not a number
or an open energy balance fails the test as well.
"""

from pathlib import Path
from typing import ClassVar, Dict, NamedTuple, Optional, Tuple

import pytest
import yaml

from hisim.energy_system.executor import run_energy_system
from tests.time_resolution_tolerances import COARSE_STEP_ENERGY_RELATIVE_TOLERANCE

pytestmark = pytest.mark.extendedbase


class HeatedDays(NamedTuple):
    """What a run of a heater gives: the thermal energy delivered/drawn and the room temperature."""

    #: The thermal energy delivered (heating) or drawn (cooling) over the run, in kWh.
    heat_in_kilowatt_hour: float
    #: The mean temperature of the room air, in °C.
    mean_room_temperature_in_celsius: float
    #: The lowest temperature of the room air, in °C.
    lowest_room_temperature_in_celsius: float


class HeaterRunCache:
    """Fixture-scoped cache of two-day heater simulations, keyed by system, window, step length and set point."""

    #: The directory of the test's energy systems.
    SYSTEMS: ClassVar[Path] = Path(__file__).resolve().parent / "energy_systems"
    #: The heating output of the heater in each system.
    HEAT_OUTPUTS: ClassVar[Dict[str, str]] = {
        "direct_electric_controllers": "ElectricHeating - ThermalOutputShPower [",
        "idealized_electric_heater": "IdealizedElectricHeater - HeatingPowerDelivered [",
    }
    #: The cooling output of the idealized heater.
    COOLING_OUTPUT: ClassVar[str] = "IdealizedElectricHeater - HeatDrawnForCoolingInWatt ["

    def __init__(self, factory: pytest.TempPathFactory) -> None:
        """Create a fresh per-module simulation cache backed by ``factory``."""
        self._factory = factory
        self._computed: Dict[Tuple[str, str, str, int, Optional[float]], HeatedDays] = {}

    def run(
        self,
        system: str,
        seconds_per_timestep: int,
        *,
        start_date: str = "2021-01-01T00:00:00",
        end_date: str = "2021-01-03T00:00:00",
        output_prefix: Optional[str] = None,
        cooling_set_temperature_in_celsius: Optional[float] = None,
    ) -> HeatedDays:
        """Return the two days of ``system`` at a step length, simulated once per cache lifetime."""
        key = (system, start_date, end_date, seconds_per_timestep, cooling_set_temperature_in_celsius)
        if key not in self._computed:
            work = self._factory.mktemp(f"{system}_{seconds_per_timestep}")
            self._computed[key] = self._simulate(
                system=system,
                seconds_per_timestep=seconds_per_timestep,
                work=work,
                start_date=start_date,
                end_date=end_date,
                output_prefix=output_prefix or self.HEAT_OUTPUTS[system],
                cooling_set_temperature_in_celsius=cooling_set_temperature_in_celsius,
            )
        return self._computed[key]

    @classmethod
    def _simulate(
        cls,
        *,
        system: str,
        seconds_per_timestep: int,
        work: Path,
        start_date: str,
        end_date: str,
        output_prefix: str,
        cooling_set_temperature_in_celsius: Optional[float],
    ) -> HeatedDays:
        """Simulate the two days of ``system`` in the directory ``work``."""
        system_path = cls.SYSTEMS / f"{system}.energy_system.yaml"
        if cooling_set_temperature_in_celsius is not None:
            raw = yaml.safe_load(system_path.read_text(encoding="utf-8"))
            thermostat = raw["components"]["RoomThermostat"]
            thermostat.setdefault("config", {})["set_cooling_temperature_in_celsius"] = cooling_set_temperature_in_celsius
            system_path = work / f"{system}.energy_system.yaml"
            system_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
        parameters = work / "days.simulation.yaml"
        parameters.write_text(
            yaml.safe_dump(
                {
                    "start_date": start_date,
                    "end_date": end_date,
                    "seconds_per_timestep": seconds_per_timestep,
                    "country": "DE",
                    "logging_level": 3,
                    "post_processing_options": [],
                }
            ),
            encoding="utf-8",
        )
        built = run_energy_system(system_path, parameters, result_directory=str(work / "results"))
        results = built.simulator.results_data_frame
        (heat,) = [name for name in results.columns if name.startswith(output_prefix)]
        (room,) = [name for name in results.columns if name.startswith("Building - TemperatureIndoorAir [")]
        return HeatedDays(
            heat_in_kilowatt_hour=float(results[heat].sum()) * seconds_per_timestep / 3.6e6,
            mean_room_temperature_in_celsius=float(results[room].mean()),
            lowest_room_temperature_in_celsius=float(results[room].min()),
        )


@pytest.fixture(name="heater_runs", scope="module")
def fixture_heater_runs(tmp_path_factory: pytest.TempPathFactory) -> HeaterRunCache:
    """Module-scoped cache of two-day runs so each (system, window, step length) simulates once."""
    return HeaterRunCache(tmp_path_factory)


@pytest.mark.parametrize("seconds_per_timestep", [900, 3600])
@pytest.mark.parametrize("system", sorted(HeaterRunCache.HEAT_OUTPUTS))
def test_the_heat_agrees_with_the_one_at_60_seconds(
    system: str, seconds_per_timestep: int, heater_runs: HeaterRunCache
) -> None:
    """Catches a controller whose heat depends on the step length."""
    reference = heater_runs.run(system, 60)
    compared = heater_runs.run(system, seconds_per_timestep)
    assert compared.heat_in_kilowatt_hour == pytest.approx(
        reference.heat_in_kilowatt_hour, rel=COARSE_STEP_ENERGY_RELATIVE_TOLERANCE
    )


@pytest.mark.parametrize("seconds_per_timestep", [60, 900, 3600])
@pytest.mark.parametrize("system", sorted(HeaterRunCache.HEAT_OUTPUTS))
def test_the_room_follows_the_thermostat(
    system: str, seconds_per_timestep: int, heater_runs: HeaterRunCache
) -> None:
    """Catches a heater that heats too little, too much, or by the calculated demand instead of the room temperature.

    With zero integral the centred 2 K proportional band is half open at 20 °C and shuts only 1 K above the set point,
    yet while the integral adapts to load changes the room dips slightly below 20 °C for some hours; a heater that
    delivers the building's calculated demand never lets it fall below 20 °C.
    """
    run = heater_runs.run(system, seconds_per_timestep)
    assert run.mean_room_temperature_in_celsius == pytest.approx(20.0, abs=0.1)
    assert 19.5 <= run.lowest_room_temperature_in_celsius < 19.99


@pytest.mark.parametrize("seconds_per_timestep", [900, 3600])
def test_idealized_heater_cooling_agrees_with_60_seconds_in_july(
    seconds_per_timestep: int, heater_runs: HeaterRunCache
) -> None:
    """Catches step-length drift in the idealized heater's summer cooling PI branch."""
    reference = heater_runs.run(
        "idealized_electric_heater",
        60,
        start_date="2021-07-01T00:00:00",
        end_date="2021-07-03T00:00:00",
        output_prefix=HeaterRunCache.COOLING_OUTPUT,
        cooling_set_temperature_in_celsius=22.0,
    )
    compared = heater_runs.run(
        "idealized_electric_heater",
        seconds_per_timestep,
        start_date="2021-07-01T00:00:00",
        end_date="2021-07-03T00:00:00",
        output_prefix=HeaterRunCache.COOLING_OUTPUT,
        cooling_set_temperature_in_celsius=22.0,
    )
    assert reference.heat_in_kilowatt_hour > 1.0
    assert compared.heat_in_kilowatt_hour == pytest.approx(
        reference.heat_in_kilowatt_hour, rel=COARSE_STEP_ENERGY_RELATIVE_TOLERANCE
    )
