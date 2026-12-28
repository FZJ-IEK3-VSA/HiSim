"""Two hydrogen fuel cells follow a household's load over a January week: 900 s and 3600 s steps against 60 s.

In ``dynamic_components`` the second fuel cell starts when more than 3,000 W are asked for and then runs its minimum hour. A long step
holds the mean of the load and not its short peaks, so both fuel cells together make less electricity than at 60 s. The owner accepted
that for this example system on 2026-12-28; the test watches that the difference does not grow.
"""

from pathlib import Path
from typing import Dict

import pytest

from hisim import loadtypes as lt
from tests.test_energy_balance_generators import balance_entry, run_household
from tests.time_resolution_tolerances import RELAXED_TOLERANCES


def electricity_of_both_fuel_cells_in_kwh(directory: Path, seconds_per_timestep: int) -> float:
    """Return the electricity both fuel cells of ``dynamic_components`` make in the first week of January 2021.

    Args:
        directory: An empty directory of its own for the run.
        seconds_per_timestep: The run's step length.

    Returns:
        The energy of the two ``ElectricityOutput`` ports, in kWh.
    """
    directory.mkdir()
    results = run_household(
        directory, "dynamic_components", start="2021-01-01", end="2021-01-08", seconds_per_timestep=seconds_per_timestep
    )
    electricity_in_kwh = 0.0
    for fuel_cell in ("CHP1", "CHP2"):
        (port,) = [
            port
            for port in balance_entry(results, fuel_cell)["ports"]
            if (port["role"], port["carrier"]) == (lt.EnergyRole.PRODUCTION.value, lt.EnergyBalanceCarrier.ELECTRICITY.value)
        ]
        electricity_in_kwh += port["total_kwh"]
    return electricity_in_kwh


@pytest.mark.extendedbase2
def test_fuel_cells_miss_no_more_of_the_load_peaks_in_long_steps_than_accepted(tmp_path: Path) -> None:
    """Catches a change that makes the fuel cells depend more on the step length than their minimum hour explains."""
    electricity_in_kwh: Dict[int, float] = {
        step: electricity_of_both_fuel_cells_in_kwh(tmp_path / f"{step}s", step) for step in (60, 900, 3600)
    }
    for step in (900, 3600):
        accepted = RELAXED_TOLERANCES[f"fuel_cells_electricity_in_a_january_week_{step}s"].tolerance
        assert electricity_in_kwh[step] == pytest.approx(electricity_in_kwh[60], rel=accepted), electricity_in_kwh
