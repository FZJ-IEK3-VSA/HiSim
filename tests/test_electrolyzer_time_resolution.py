"""A week of the electrolyzer uses the same electricity and makes the same hydrogen at 900 s and 3600 s as at 60 s.

Its controller rounds a start-up to the nearest whole number of steps. Rounded up instead, each start would cost a step of 900 s for the
125 s this machine needs, and the electrolyzer would run 3 % less than at 60 s.
"""

import datetime
from pathlib import Path
from typing import ClassVar, Dict

import pytest

from hisim.calculation_scope import CalculationScope
from hisim.components.generic_electrolyzer_h2 import Electrolyzer
from hisim.energy_system.executor import build_energy_system
from hisim.simulationparameters import SimulationParameters
from tests.time_resolution_tolerances import COARSE_STEP_ENERGY_RELATIVE_TOLERANCE


class JanuaryWeek:
    """The first week of January of the recorded plant, on its recorded wind."""

    ENERGY_SYSTEM: ClassVar[Path] = Path(__file__).resolve().parents[1] / "energy_systems" / "electrolyzer_with_renewables.energy_system.yaml"
    START: ClassVar[datetime.datetime] = datetime.datetime(2021, 1, 1)

    @classmethod
    def totals(cls, seconds_per_timestep: int, run_directory: Path) -> Dict[str, float]:
        """Return the hydrogen made in kg, the electricity used in kWh and the operating time in h.

        Args:
            seconds_per_timestep: The step length, in s.
            run_directory: The directory for the results.
        """
        parameters = SimulationParameters(
            start_date=cls.START, end_date=cls.START + datetime.timedelta(days=7), seconds_per_timestep=seconds_per_timestep
        )
        parameters.result_directory = str(run_directory)
        with CalculationScope.open(label="electrolyzer week", run_directory=str(run_directory)):
            simulator = build_energy_system(cls.ENERGY_SYSTEM, parameters).simulator
            simulator.run_all_timesteps()
            last_step = simulator.results_data_frame.iloc[-1]
        return {
            name: float(next(value for column, value in last_step.items() if f"Electrolyzer - {name} [" in str(column)))
            for name in Electrolyzer.CUMULATIVE_TOTALS
        }


@pytest.mark.base
def test_long_steps_make_the_hydrogen_of_one_minute_steps(tmp_path: Path) -> None:
    """Catches a start-up that a run with long steps makes much longer than it is."""
    reference = JanuaryWeek.totals(60, tmp_path / "60")
    assert reference[Electrolyzer.TotalHydrogenProduced] > 1000.0
    for seconds_per_timestep in (900, 3600):
        totals = JanuaryWeek.totals(seconds_per_timestep, tmp_path / str(seconds_per_timestep))
        assert totals == pytest.approx(reference, rel=COARSE_STEP_ENERGY_RELATIVE_TOLERANCE), seconds_per_timestep
