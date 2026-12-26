"""Shared framework for PostProcessingOptions integration tests."""
from __future__ import annotations

import datetime
import fnmatch
import os
import stat as _stat
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Iterable, Sequence
from uuid import uuid4

from hisim import component as cp, log
from hisim.component_wrapper import ComponentWrapper
from hisim.contracts.run_record import RunParameters
from hisim.energy_system.executor import build_energy_system
from hisim.postprocessing import postprocessing_main
from hisim.postprocessing.postprocessing_datatransfer import PostProcessingDataTransfer
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.result_path_provider import ResultPathProvider, RunMode
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator

REPO_ROOT = Path(__file__).resolve().parent.parent
ENERGY_SYSTEMS = REPO_ROOT / "energy_systems"
SETUP_MODULE_NAME = "simple_system_setup_one"
HOUSEHOLD_SETUP_MODULE_NAME = "basic_household"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


DEPENDENCIES_BY_OPTION: dict[PostProcessingOptions, tuple[PostProcessingOptions, ...]] = {
    PostProcessingOptions.WRITE_KPIS_TO_JSON: (PostProcessingOptions.COMPUTE_KPIS,),
    PostProcessingOptions.EXPORT_MONTHLY_RESULTS: (PostProcessingOptions.EXPORT_TO_CSV,),
    PostProcessingOptions.EXPORT_RESULTS_IN_ONE_FILE: (PostProcessingOptions.EXPORT_TO_CSV,),
}

OPTIONS_USING_SINGLE_DAY_MINUTELY_BASELINE = {
    PostProcessingOptions.PLOT_SPECIAL_TESTING_SINGLE_DAY,
}

OPTIONS_USING_HOUSEHOLD_BASELINE = {
    PostProcessingOptions.COMPUTE_KPIS,
    PostProcessingOptions.WRITE_KPIS_TO_JSON,
}


@dataclass
class PreparedPostProcessingCase:
    """Reusable simulation output for isolated postprocessing option runs."""

    simulator: Simulator
    ppdt: PostProcessingDataTransfer


@dataclass
class PostProcessingOptionTestFramework:
    """Runs one PostProcessingOptions value against a common prepared result set."""

    _yearly_hourly_case: PreparedPostProcessingCase | None = None
    _single_day_minutely_case: PreparedPostProcessingCase | None = None
    _household_single_day_hourly_case: PreparedPostProcessingCase | None = None
    _runs_by_option: dict[PostProcessingOptions, Path] = field(default_factory=dict)

    def run(
        self,
        option: PostProcessingOptions,
        expected_files: Sequence[str] | None = None,
        extra_options: Sequence[PostProcessingOptions] = (),
    ) -> None:
        """Run postprocessing for one option plus the minimal required support options.

        Args:
            option: The PostProcessingOptions value to exercise; it also chooses the prepared run.
            expected_files: Optional glob/path patterns that must each match at
                least one file produced by postprocessing. When ``None``, no
                file-pattern assertion is performed.
            extra_options: Further options to switch on in the same run, after the option and its
                support options; for a test of how several options work together.

        Raises:
            AssertionError: If postprocessing creates or updates no files, or if
                any pattern in ``expected_files`` does not match a generated file.
        """

        case = self._case_for_option(option)
        options = _deduplicate([*self._options_for(option), *extra_options])
        run_directory = _result_directory_for(option)
        os.makedirs(run_directory, exist_ok=True)
        self._runs_by_option[option] = Path(run_directory)

        simulation_parameters = _clone_simulation_parameters(
            source=case.ppdt.simulation_parameters,
            result_directory=run_directory,
            post_processing_options=options,
        )
        ppdt = _clone_ppdt(case=case, simulation_parameters=simulation_parameters)

        log.current_logger().reset()
        log.current_logger().setup(run_directory)
        files_before_postprocessing = _file_signatures_below(run_directory)
        post_processor = postprocessing_main.PostProcessor()
        if option == PostProcessingOptions.OPEN_DIRECTORY_IN_EXPLORER:
            post_processor.open_dir_in_file_explorer = lambda ppdt: None  # type: ignore[method-assign]
        port_energies = post_processor.run(ppdt=ppdt)
        if PostProcessingOptions.requests_lifecycle_costs(options):
            economics_input = case.simulator.freeze_economics_input(
                run_record=ppdt.run_record,
                port_energies=port_energies,
                simulation_parameters=simulation_parameters,
            )
            Simulator.compute_lifecycle_costs(economics_input)
        files_after_postprocessing = _file_signatures_below(run_directory)
        files_changed_by_postprocessing = _changed_files(
            before=files_before_postprocessing,
            after=files_after_postprocessing,
        )

        assert files_changed_by_postprocessing, (
            f"{option.name} did not create or update any file in {run_directory}. "
            "Each PostProcessingOptions test is expected to produce at least one file-system artifact."
        )
        if expected_files is not None:
            _assert_expected_files_exist(
                option=option,
                run_directory=run_directory,
                expected_files=expected_files,
                files_after_postprocessing=set(files_after_postprocessing),
            )

    def _case_for_option(self, option: PostProcessingOptions) -> PreparedPostProcessingCase:
        if option in OPTIONS_USING_SINGLE_DAY_MINUTELY_BASELINE:
            if self._single_day_minutely_case is None:
                self._single_day_minutely_case = _prepare_case(
                    setup_module_name=SETUP_MODULE_NAME,
                    start_date=datetime.datetime(2021, 1, 1),
                    end_date=datetime.datetime(2021, 1, 2),
                    seconds_per_timestep=60,
                    test_name_prefix="postprocessing_options_base_single_day_minutely",
                )
            return self._single_day_minutely_case

        if option in OPTIONS_USING_HOUSEHOLD_BASELINE:
            if self._household_single_day_hourly_case is None:
                self._household_single_day_hourly_case = _prepare_case(
                    setup_module_name=HOUSEHOLD_SETUP_MODULE_NAME,
                    start_date=datetime.datetime(2021, 1, 1),
                    end_date=datetime.datetime(2021, 1, 2),
                    seconds_per_timestep=3600,
                    test_name_prefix="postprocessing_options_base_household_single_day_hourly",
                )
            return self._household_single_day_hourly_case

        if self._yearly_hourly_case is None:
            self._yearly_hourly_case = _prepare_case(
                setup_module_name=SETUP_MODULE_NAME,
                start_date=datetime.datetime(2021, 1, 1),
                end_date=datetime.datetime(2022, 1, 1),
                seconds_per_timestep=3600,
                test_name_prefix="postprocessing_options_base_yearly_hourly",
            )
        return self._yearly_hourly_case

    def run_exactly(self, options: Sequence[PostProcessingOptions], test_name_prefix: str) -> Path:
        """Post-process the yearly hourly run with exactly ``options``, adding no prerequisite.

        :meth:`run` adds the options an option needs; a test that checks what happens without
        one of them calls this instead. Example: ``run_exactly([WRITE_KPIS_TO_JSON],
        "no_compute_kpis")`` leaves out ``COMPUTE_KPIS``.

        Args:
            options: The post-processing options of the run, as given.
            test_name_prefix: Prefix of the result directory this run owns.

        Returns:
            The result directory the post-processing wrote into.
        """
        case = self._case_for_option(PostProcessingOptions.PLOT_LINE)
        run_directory = _result_directory_for_prefix(test_name_prefix)
        os.makedirs(run_directory, exist_ok=True)
        simulation_parameters = _clone_simulation_parameters(
            source=case.ppdt.simulation_parameters,
            result_directory=run_directory,
            post_processing_options=list(options),
        )
        ppdt = _clone_ppdt(case=case, simulation_parameters=simulation_parameters)
        log.current_logger().reset()
        log.current_logger().setup(run_directory)
        port_energies = postprocessing_main.PostProcessor().run(ppdt=ppdt)
        if PostProcessingOptions.requests_lifecycle_costs(options):
            economics_input = case.simulator.freeze_economics_input(
                run_record=ppdt.run_record,
                port_energies=port_energies,
                simulation_parameters=simulation_parameters,
            )
            Simulator.compute_lifecycle_costs(economics_input)
        return Path(run_directory)

    @staticmethod
    def _options_for(option: PostProcessingOptions) -> list[PostProcessingOptions]:
        options = list(DEPENDENCIES_BY_OPTION.get(option, ()))
        options.append(option)
        return _deduplicate(options)


def _prepare_case(
    setup_module_name: str,
    start_date: datetime.datetime,
    end_date: datetime.datetime,
    seconds_per_timestep: int,
    test_name_prefix: str,
    scenario_name: str = "",
    description: str = "",
    post_processing_options: Sequence[PostProcessingOptions] | None = None,
) -> PreparedPostProcessingCase:
    """Run one system setup once, so that several option tests can post-process its results.

    Args:
        setup_module_name: Energy-system stem under ``energy_systems/`` whose
            ``<stem>.energy_system.yaml`` builds the run.
        start_date: First moment of the simulated period.
        end_date: Moment the simulated period ends.
        seconds_per_timestep: Resolution of the run.
        test_name_prefix: Prefix of the result directory this run owns.
        scenario_name: The name the run gives itself, as a setup function would set it; the
            simulator falls back to the module file name when it is empty.
        description: The run's one-line description, as the Python entry point would set it.
        post_processing_options: The options the simulator itself sees, for a test of what the
            simulator prepares for them; the aggregates are then left as the simulator made them.
            When None, the run has no options and every aggregate is computed afterwards, so
            that any option can post-process it.

    Returns:
        The finished run and the transfer object over its results.
    """
    simulation_parameters = SimulationParameters(
        start_date=start_date,
        end_date=end_date,
        seconds_per_timestep=seconds_per_timestep,
    )
    if post_processing_options is not None:
        simulation_parameters.post_processing_options = list(post_processing_options)
    simulation_parameters.result_directory = _result_directory_for_prefix(test_name_prefix)

    energy_system_path = ENERGY_SYSTEMS / f"{setup_module_name}.energy_system.yaml"
    simulator = build_energy_system(energy_system_path, simulation_parameters).simulator
    simulator.scenario_name = scenario_name
    simulator.description = description

    simulator.prepare_simulation_directory()
    log.current_logger().reset()
    log.current_logger().setup(simulation_parameters.result_directory)
    simulator.prepare_calculation()
    simulator.connect_all_components()

    all_result_lines: list[list[float]] = []
    single_timestep_values = cp.SingleTimeStepValues(number_of_values=len(simulator.all_outputs))
    start_counter = time.perf_counter()
    for step in range(simulation_parameters.timesteps):
        single_timestep_values, _, _ = simulator.process_one_timestep(step, single_timestep_values)
        all_result_lines.append(single_timestep_values.values.copy())

    ppdt = simulator.prepare_post_processing(all_result_lines, start_counter)
    if post_processing_options is not None:
        return PreparedPostProcessingCase(simulator=simulator, ppdt=ppdt)
    (
        ppdt.results_cumulative,
        ppdt.results_monthly,
        ppdt.results_daily,
        ppdt.results_hourly,
    ) = simulator.get_std_results(ppdt.results)
    ppdt.run_record = replace(
        ppdt.run_record,
        results_cumulative=ppdt.results_cumulative,
        results_monthly=ppdt.results_monthly,
        results_daily=ppdt.results_daily,
        results_hourly=ppdt.results_hourly,
    )

    return PreparedPostProcessingCase(simulator=simulator, ppdt=ppdt)


def _clone_simulation_parameters(
    source: SimulationParameters,
    result_directory: str,
    post_processing_options: list[PostProcessingOptions],
) -> SimulationParameters:
    simulation_parameters = SimulationParameters(
        start_date=source.start_date,
        end_date=source.end_date,
        seconds_per_timestep=source.seconds_per_timestep,
        result_directory=result_directory,
        post_processing_options=post_processing_options,
        logging_level=source.logging_level,
        skip_finished_results=source.skip_finished_results,
        surplus_control=source.surplus_control,
        cache_dir_path=source.cache_dir_path,
        multiple_buildings=source.multiple_buildings,
        log_connections=source.log_connections,
    )
    simulation_parameters.figure_format = source.figure_format
    return simulation_parameters


def _clone_ppdt(
    case: PreparedPostProcessingCase,
    simulation_parameters: SimulationParameters,
    wrapped_components: list[ComponentWrapper] | None = None,
) -> PostProcessingDataTransfer:
    """Copy a prepared run's data transfer object, with other parameters or components.

    Args:
        case: The prepared run whose results the copy carries.
        simulation_parameters: The parameters the copy is post-processed under.
        wrapped_components: Components the copy reports on, for a test that needs a
            component list the prepared run does not have; the prepared run's own
            components when omitted.

    Returns:
        A data transfer object over the prepared run's results.
    """
    if wrapped_components is None:
        frozen_components = case.ppdt.run_record.components
        resolved_wrapped = case.ppdt.wrapped_components
    else:
        resolved_wrapped = wrapped_components
        frozen_components = tuple(wrapped.my_component.run_record() for wrapped in wrapped_components)
    run_record = replace(
        case.ppdt.run_record,
        components=frozen_components,
        run_parameters=RunParameters.from_simulation_parameters(simulation_parameters),
        results_monthly=case.ppdt.results_monthly,
        results_hourly=case.ppdt.results_hourly,
        results_cumulative=case.ppdt.results_cumulative,
        results_daily=case.ppdt.results_daily,
    )
    cloned = PostProcessingDataTransfer(
        results=case.ppdt.results,
        all_outputs=case.ppdt.all_outputs,
        simulation_parameters=simulation_parameters,
        wrapped_components=resolved_wrapped,
        mode=case.ppdt.mode,
        setup_function=case.ppdt.setup_function,
        module_filename=case.ppdt.module_filename,
        execution_time_in_s=case.ppdt.execution_time_in_s,
        scenario_name=case.ppdt.scenario_name,
        description=case.ppdt.description,
        setup_kind=case.ppdt.setup_kind,
        results_monthly=case.ppdt.results_monthly,
        results_hourly=case.ppdt.results_hourly,
        results_cumulative=case.ppdt.results_cumulative,
        results_daily=case.ppdt.results_daily,
        kpi_collection_dict={},
        run_record=run_record,
    )
    if (
        wrapped_components is None
        and PostProcessingOptions.COMPUTE_KPIS in simulation_parameters.post_processing_options
        and any(component.kpi_entries is None for component in cloned.run_record.components)
    ):
        case.simulator.freeze_component_kpis(cloned)
    return cloned


def _result_directory_for(option: PostProcessingOptions) -> str:
    return _result_directory_for_prefix(f"postprocessing_option_{option.name.lower()}")


def _result_directory_for_prefix(prefix: str) -> str:
    ResultPathProvider.reset_ambient()
    ResultPathProvider.current().configure(
        run_mode=RunMode.TEST,
        test_name=f"{prefix}_{uuid4().hex}",
    )
    result_directory = ResultPathProvider.current().get_result_directory_name()
    if result_directory is None:
        raise ValueError("Result directory could not be determined for postprocessing option test.")
    return str(result_directory)


def _deduplicate(options: Iterable[PostProcessingOptions]) -> list[PostProcessingOptions]:
    unique_options: list[PostProcessingOptions] = []
    for option in options:
        if option not in unique_options:
            unique_options.append(option)
    return unique_options


def _file_signatures_below(directory: str) -> dict[Path, tuple[int, int]]:
    root = Path(directory)
    if not root.exists():
        return {}
    signatures: dict[Path, tuple[int, int]] = {}
    for path in root.rglob("*"):
        try:
            st = path.stat()
        except OSError:
            continue
        if _stat.S_ISREG(st.st_mode):
            signatures[path.relative_to(root)] = (st.st_size, st.st_mtime_ns)
    return signatures


def _changed_files(
    before: dict[Path, tuple[int, int]],
    after: dict[Path, tuple[int, int]],
) -> set[Path]:
    return {path for path, signature in after.items() if path not in before or before[path] != signature}


def _assert_expected_files_exist(
    option: PostProcessingOptions,
    run_directory: str,
    expected_files: Sequence[str],
    files_after_postprocessing: set[Path],
) -> None:
    missing_patterns = [
        pattern
        for pattern in expected_files
        if not any(_matches_pattern(path=path, pattern=pattern) for path in files_after_postprocessing)
    ]
    generated_files = sorted(path.as_posix() for path in files_after_postprocessing)
    assert not missing_patterns, (
        f"{option.name} did not create the expected file pattern(s) in {run_directory}: "
        + ", ".join(missing_patterns)
        + "\nGenerated files:\n"
        + ("\n".join(generated_files) if generated_files else "<none>")
    )


def _matches_pattern(path: Path, pattern: str) -> bool:
    normalized_path = path.as_posix()
    normalized_pattern = pattern.replace("\\", "/")
    return path.match(normalized_pattern) or fnmatch.fnmatch(normalized_path, normalized_pattern)
