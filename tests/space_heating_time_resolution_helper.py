"""Shared live week-run helper for the space-heating time-resolution tests."""

from pathlib import Path
from typing import Any, ClassVar, Dict, List, Tuple

import pytest
import yaml

from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system


class SpaceHeatingWeekRuns:
    """A week of a twin with a buffer at one step length, and how many passes its steps needed."""

    #: The repository's root.
    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: The weeks, Monday to Monday, of the runs: one in the heating season and one outside it.
    WEEKS: ClassVar[Dict[str, Tuple[str, str]]] = {
        "january": ("2021-01-11T00:00:00", "2021-01-18T00:00:00"),
        "july": ("2021-07-12T00:00:00", "2021-07-19T00:00:00"),
    }

    #: The twins with a buffer that the iterated buffer is run in, one per generator kind of the golden gate.
    ITERATED_TWINS: ClassVar[Tuple[str, ...]] = (
        "household_gas_building_sizer",
        "household_pellets_building_sizer",
        "household_heatpump_building_sizer",
        "household_heatpump_solar_thermal_building_sizer",
    )

    #: The step lengths of the iterated buffer's runs, s: up to the default part-load threshold of 600 s.
    ITERATED_SECONDS: ClassVar[Tuple[int, ...]] = (300, 600)

    #: The twins the start-of-step buffer is run in at the coarse step lengths.
    START_OF_STEP_TWINS: ClassVar[Tuple[str, ...]] = (
        "household_gas_building_sizer",
        "household_heatpump_building_sizer",
    )

    #: The step lengths of the start-of-step buffer's runs, s: above the threshold.
    START_OF_STEP_SECONDS: ClassVar[Tuple[int, ...]] = (900, 1800, 3600)

    #: The split test module that runs each twin's live week checks.
    TWIN_MODULES: ClassVar[Dict[str, str]] = {
        "household_gas_building_sizer": "test_space_heating_time_resolution_gas.py",
        "household_pellets_building_sizer": "test_space_heating_time_resolution_pellets.py",
        "household_heatpump_building_sizer": "test_space_heating_time_resolution_heatpump.py",
        "household_heatpump_solar_thermal_building_sizer": "test_space_heating_time_resolution_heatpump_solar_thermal.py",
    }

    #: The asserted bound on any step's passes with the iterated buffer.
    ITERATED_LARGEST_PASS_COUNT: ClassVar[int] = 50

    #: Measured on 2026-10-18, recorded and not asserted: per (twin, week, step length in s) the largest pass count of
    #: any step, the number of forced steps of the week, and the heat delivered to the building over the week against
    #: the same week at 60 s, a fraction (predefined occupancy, as the runs).
    MEASURED: ClassVar[Dict[Tuple[str, str, int], Tuple[int, int, float]]] = {
        ("household_gas_building_sizer", "january", 300): (21, 1559, -0.0002),
        ("household_gas_building_sizer", "january", 600): (35, 938, +0.0002),
        ("household_gas_building_sizer", "january", 900): (12, 1, -0.0015),
        ("household_gas_building_sizer", "january", 1800): (13, 1, -0.0021),
        ("household_gas_building_sizer", "january", 3600): (19, 24, -0.0130),
        ("household_gas_building_sizer", "july", 300): (17, 285, -0.0098),
        ("household_gas_building_sizer", "july", 600): (25, 192, -0.0180),
        ("household_heatpump_building_sizer", "january", 300): (23, 463, -0.0095),
        ("household_heatpump_building_sizer", "january", 600): (25, 817, -0.0104),
        ("household_heatpump_building_sizer", "january", 900): (28, 49, -0.0027),
        ("household_heatpump_building_sizer", "january", 1800): (44, 24, -0.0020),
        ("household_heatpump_building_sizer", "january", 3600): (75, 16, -0.0137),
        ("household_heatpump_building_sizer", "july", 300): (22, 116, -0.0703),
        ("household_heatpump_building_sizer", "july", 600): (26, 155, -0.0654),
        ("household_heatpump_solar_thermal_building_sizer", "january", 300): (21, 487, +0.0071),
        ("household_heatpump_solar_thermal_building_sizer", "january", 600): (25, 824, +0.0026),
        ("household_heatpump_solar_thermal_building_sizer", "july", 300): (21, 68, -0.0049),
        ("household_heatpump_solar_thermal_building_sizer", "july", 600): (23, 82, -0.0017),
        ("household_pellets_building_sizer", "january", 300): (15, 616, -0.0001),
        ("household_pellets_building_sizer", "january", 600): (21, 860, -0.0001),
        ("household_pellets_building_sizer", "july", 300): (15, 16, -0.0098),
        ("household_pellets_building_sizer", "july", 600): (21, 30, -0.0180),
    }

    @classmethod
    def iterated_parameters(cls) -> List[Any]:
        """One parameter per step length and week of the iterated buffer."""
        return [
            pytest.param(seconds, week, id=f"{seconds}s-{week}")
            for seconds in cls.ITERATED_SECONDS
            for week in cls.WEEKS
        ]

    @classmethod
    def run(cls, twin: str, seconds_per_timestep: int, week: str, work: Path) -> List[Tuple[int, bool]]:
        """Run a twin over one of :attr:`WEEKS` at a step length; return every step's passes and whether it was forced."""
        model = yaml.safe_load((cls.ROOT / "energy_systems" / f"{twin}.composed.energy_system.yaml").read_text(encoding="utf-8"))
        for entry in model["components"].values():
            if str(entry.get("class", "")).endswith("LpgHousehold"):
                entry.setdefault("config", {})["data_acquisition_mode"] = "USE_PREDEFINED_PROFILE"
        energy_system = work / f"{twin}.composed.energy_system.yaml"
        energy_system.write_text(yaml.safe_dump(model, sort_keys=False), encoding="utf-8")
        parameters_path = work / "week.simulation.yaml"
        start, end = cls.WEEKS[week]
        parameters_path.write_text(
            yaml.safe_dump(
                {
                    "start_date": start,
                    "end_date": end,
                    "seconds_per_timestep": seconds_per_timestep,
                    "country": "DE",
                    "logging_level": 3,
                    "post_processing_options": [],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        steps: List[Tuple[int, bool]] = []
        results_directory = work / "results"
        with CalculationScope.open(label=str(energy_system), run_directory=str(results_directory)):
            parameters = SimulationParametersReader.read(parameters_path)
            parameters.result_directory = str(results_directory)
            simulator = build_energy_system(energy_system, parameters, assembly_resolver=None).simulator
            step_function = simulator.process_one_timestep

            def counting_step(timestep: int, previous_stsv: Any) -> Any:
                """The simulator's step, noting its passes and its forcing."""
                result = step_function(timestep, previous_stsv)
                steps.append((result[1], result[2]))
                return result

            setattr(simulator, "process_one_timestep", counting_step)  # noqa: B010  # wrap bound method for step counting
            simulator.run_all_timesteps()
        return steps


def check_iterated_week(twin: str, seconds_per_timestep: int, week: str, tmp_path: Path) -> None:
    """Assert that a twin finishes an iterated-buffer week within :attr:`SpaceHeatingWeekRuns.ITERATED_LARGEST_PASS_COUNT`."""
    steps = SpaceHeatingWeekRuns.run(twin, seconds_per_timestep, week, tmp_path)
    start, end = SpaceHeatingWeekRuns.WEEKS[week]
    assert len(steps) == 7 * 86400 // seconds_per_timestep, (start, end, len(steps))
    largest_pass_count = max(passes for passes, _ in steps)
    assert largest_pass_count < SpaceHeatingWeekRuns.ITERATED_LARGEST_PASS_COUNT, largest_pass_count


def check_start_of_step_week(twin: str, seconds_per_timestep: int, tmp_path: Path) -> None:
    """Assert that a twin finishes a January start-of-step-buffer week without aborting."""
    steps = SpaceHeatingWeekRuns.run(twin, seconds_per_timestep, "january", tmp_path)
    assert len(steps) == 7 * 86400 // seconds_per_timestep
