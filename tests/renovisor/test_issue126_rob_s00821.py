"""Request rob-s00821 of renovisorissues #126 completes: the case of bead hisim-component-physics-4g9.132.

On main 569e2f018 (2026-12-02) and up to PR #1339, this request (an Irish 2015 house of 147 m2 with a facade U of
4.5 W/m2K, an air-source heat pump and a 100 m2 solar-thermal collector on the hot-water storage) ended its run
with exit 5: "More than 1500 passes in time step 3496". The heat pump in hot-water mode, the DHWStorage and the
collector kept exchanging values that moved by about the convergence tolerance, a limit cycle. Since PR #1315
the translator sizes the house at Ireland's design temperature of -3 degC instead of -7 degC, which sizes the heat
pump at 29.8 kW instead of 34.6 kW, and the run completes with a largest pass count of 78 up to 8 February.

The cycle itself is still in the components; the request no longer reaches it. Bead
hisim-hot-water-solar-cycle-18af holds it, with its reproducer in ``issue126_rob_s00821/reproducer/``.

The request file is the issue's v1 request restated as v2 by hand (see its header). It lives in
``issue126_rob_s00821/`` beside the reproducer, as the v1 mockup lives in ``v1_mockup/``: a file the backend sent
is kept verbatim instead of being built in code.
"""

import datetime
from pathlib import Path
from typing import ClassVar

import pytest

from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import build_energy_system
from hisim.renovisor.run import Calculation, ExitCode
from hisim.simulationparameters import SimulationParameters


@pytest.mark.system_setups
class TestRobS00821Completes:
    """rob-s00821, translated and run from 1 January to 8 February 2019 at 900 s, settles every step."""

    #: The directory of this case's files.
    DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parent / "issue126_rob_s00821"
    #: The request the backend sent, restated as schema version 2.
    REQUEST: ClassVar[Path] = DIRECTORY / "rob-s00821.calculation-request.yaml"
    #: The recorded twins the translator starts from.
    BASE_FILES: ClassVar[Path] = Path(__file__).resolve().parents[2] / "energy_systems"
    #: The window: it ends two days after step 3496 (6 February, 10:00), where the run used to fail.
    START: ClassVar[datetime.datetime] = datetime.datetime(2019, 1, 1)
    END: ClassVar[datetime.datetime] = datetime.datetime(2019, 2, 8)
    #: The step length of every RenoVisor calculation.
    SECONDS_PER_TIMESTEP: ClassVar[int] = 900
    #: The largest pass count the test accepts. main needs 78; the simulator gives up above 1500 at 900 s.
    LARGEST_PASS_COUNT_ACCEPTED: ClassVar[int] = 300

    def test_the_request_translates_and_every_step_settles_well_below_the_pass_limit(self, tmp_path: Path) -> None:
        """The request translates, and its run to 8 February completes with every step far below the pass limit.

        This catches the limit cycle of bead 4g9.132: a step that never settles reaches 1500 passes, the simulator
        raises "More than 1500 passes in time step 3496", and the RenoVisor calculation ends with exit 5. A run
        that gets close to that again fails the pass count check before it fails the run.

        The run goes through a calculation scope whose output directory is under ``tmp_path``, so its write guard
        fails the test on any write outside it and the cache directories.
        """
        translated = tmp_path / "translated"
        exit_code = Calculation(
            request_path=self.REQUEST, output_directory=translated, base_files_directory=self.BASE_FILES
        ).translate_only()
        assert exit_code == ExitCode.FINISHED
        (energy_system,) = translated.glob("renovisor_*.energy_system.yaml")

        run_directory = tmp_path / "run"
        parameters = SimulationParameters(
            start_date=self.START,
            end_date=self.END,
            seconds_per_timestep=self.SECONDS_PER_TIMESTEP,
            country="IE",
            result_directory=str(run_directory),
            post_processing_options=[],
            logging_level=3,
        )
        with CalculationScope.open(label=str(self.REQUEST), run_directory=run_directory):
            simulator = build_energy_system(energy_system, parameters).simulator
            simulator.run_all_timesteps()

        assert len(simulator.pass_counts) == parameters.timesteps
        assert max(simulator.pass_counts) <= self.LARGEST_PASS_COUNT_ACCEPTED
