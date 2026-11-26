"""The reference of the Rust loop gives the simulator's results bit for bit.

The Rust loop will hold the step values in one vector of floats and call every component without a Rust twin back
into Python with only its input sources and its own output slots (``hisim/rust_engine/reference_loop.py``). The
reference loop does that in Python; these tests run real energy systems once through the simulator's own loop and
once through the reference loop, and compare every value of every step exactly.
"""

from pathlib import Path

import pandas as pd
import pytest
import yaml

from hisim.energy_system.executor import run_energy_system
from hisim.rust_engine import reference_loop

pytestmark = pytest.mark.extendedbase

#: The energy systems compared: the heat-pump household, and the setup whose heat distribution controller reads its
#: own output past its ports.
FILES = (
    "household_heatpump_building_sizer.energy_system.yaml",
    "automatic_default_connections.energy_system.yaml",
)

#: A January day, when the heat pump, the storages and the controllers all switch.
WINTER_DAY = ("2021-01-10T00:00:00", "2021-01-11T00:00:00")


def results_of(file_name: str, directory: Path, seconds_per_timestep: int, reference: bool) -> pd.DataFrame:
    """Simulate one energy system over the winter day and return its result frame, checking which loop ran it."""
    directory.mkdir(parents=True)
    parameters = directory / "winter_day.simulation.yaml"
    settings = {
        "start_date": WINTER_DAY[0],
        "end_date": WINTER_DAY[1],
        "seconds_per_timestep": seconds_per_timestep,
        "country": "DE",
        "logging_level": 3,
        "post_processing_options": [],
    }
    parameters.write_text(yaml.safe_dump(settings, sort_keys=False), encoding="utf-8")
    energy_systems = Path(__file__).resolve().parents[1] / "energy_systems"
    built = run_energy_system(energy_systems / file_name, parameters, result_directory=str(directory / "results"))
    ran_reference = isinstance(getattr(built.simulator.process_one_timestep, "__self__", None), reference_loop.ReferenceLoop)
    assert ran_reference == reference, "the run did not use the loop the test asked for"
    return built.simulator.results_data_frame


@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
@pytest.mark.parametrize("file_name", FILES)
def test_the_reference_loop_gives_the_simulators_results_bit_for_bit(
    file_name: str, seconds_per_timestep: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A difference means the loop plan, the order of the calls or the gathering of a component's values is wrong,
    and the Rust loop built from them would be too."""
    monkeypatch.delenv(reference_loop.ENGINE_VARIABLE, raising=False)
    simulator_results = results_of(file_name, tmp_path / "simulator", seconds_per_timestep, reference=False)
    monkeypatch.setenv(reference_loop.ENGINE_VARIABLE, "reference")
    reference_results = results_of(file_name, tmp_path / "reference", seconds_per_timestep, reference=True)
    pd.testing.assert_frame_equal(reference_results, simulator_results, check_exact=True)
