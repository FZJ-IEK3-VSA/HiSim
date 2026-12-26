"""Data Transfer Object to get all the result data to the post processing."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

import pandas as pd

from hisim.contracts.run_record import PostProcessingInput, RunParameters
from hisim.contracts.setup_kind import SetupKind
from hisim.simulationparameters import SimulationParameters


class PostProcessingDataTransfer:
    """Bundles simulation results and metadata for post-processing routines.

    Carries the frozen :class:`~hisim.contracts.run_record.PostProcessingInput`
    (:attr:`run_record`) built by :class:`~hisim.simulator.Simulator`, which
    every post-processing reader consumes instead of live component objects.
    The legacy ``all_outputs`` and ``wrapped_components`` slots remain on the
    carrier only for external callers that still construct it directly; neither
    post-processing nor economics reads them.
    """

    def __init__(
        self,
        results: pd.DataFrame,
        all_outputs: Sequence[Any],
        simulation_parameters: SimulationParameters,
        wrapped_components: Sequence[Any],
        mode: int,
        setup_function: str,
        module_filename: str,
        execution_time_in_s: float,
        results_monthly: Optional[pd.DataFrame],
        results_hourly: Optional[pd.DataFrame],
        results_cumulative: Optional[pd.DataFrame],
        results_daily: Optional[pd.DataFrame],
        kpi_collection_dict: Optional[Dict[str, Any]] = None,
        scenario_name: str = "",
        description: str = "",
        setup_kind: Optional[SetupKind] = None,
        run_record: Optional[PostProcessingInput] = None,
    ) -> None:
        """Initialize a PostProcessingDataTransfer instance.

        Args:
            results: DataFrame containing all simulation time-series results.
            all_outputs: Registered simulation outputs (retained for ``hisim.economics.bridge``).
            simulation_parameters: SimulationParameters defining the simulation configuration.
            wrapped_components: Wrapped component instances (retained for ``hisim.economics.bridge``).
            mode: Integer identifier for the simulation mode.
            setup_function: Name of the setup function used to configure the simulation.
            module_filename: Filename of the Python module containing the setup function.
            execution_time_in_s: Total wall-clock time of the simulation run in seconds.
            results_monthly: Optional monthly-aggregated results DataFrame.
            results_hourly: Optional hourly-aggregated results DataFrame.
            results_cumulative: Optional cumulative results DataFrame.
            results_daily: Optional daily-aggregated results DataFrame.
            kpi_collection_dict: Optional dictionary of KPI name to KPI value mappings.
                Defaults to an empty dict if not provided.
            scenario_name: Name of the scenario this run represents, as the simulator
                carries it. No post-processing artifact reads it since the pyam
                scenario-evaluation export retired. Empty when the run was not named.
            description: One-line description of the run, as the simulator carries it.
                Empty when the run has no description.
            setup_kind: What the simulated system is, as the setup declared it.
            run_record: Frozen :class:`PostProcessingInput` built by the simulator.
                When omitted and both ``all_outputs`` and ``wrapped_components`` are empty,
                an empty frozen record is constructed from the remaining arguments.
        """
        if kpi_collection_dict is None:
            kpi_collection_dict = {}
        self.results: pd.DataFrame = results
        self.all_outputs: List[Any] = list(all_outputs)
        self.simulation_parameters: SimulationParameters = simulation_parameters
        self.wrapped_components: List[Any] = list(wrapped_components)
        self.mode: int = mode
        self.setup_function: str = setup_function
        self.module_filename: str = module_filename
        self.execution_time_in_s: float = execution_time_in_s
        self.results_monthly: Optional[pd.DataFrame] = results_monthly
        self.results_hourly: Optional[pd.DataFrame] = results_hourly
        self.results_cumulative: Optional[pd.DataFrame] = results_cumulative
        self.results_daily: Optional[pd.DataFrame] = results_daily
        self.post_processing_options: List[Any] = list(simulation_parameters.post_processing_options)
        self.kpi_collection_dict: Dict[str, Any] = kpi_collection_dict
        self.scenario_name: str = scenario_name
        self.description: str = description
        self.setup_kind: Optional[SetupKind] = setup_kind
        if run_record is not None:
            self.run_record: PostProcessingInput = run_record
        elif not self.all_outputs and not self.wrapped_components:
            self.run_record = PostProcessingInput(
                results=results,
                outputs=(),
                components=(),
                run_parameters=RunParameters.from_simulation_parameters(simulation_parameters),
                mode=mode,
                setup_function=setup_function,
                module_filename=module_filename,
                execution_time_in_s=execution_time_in_s,
                scenario_name=scenario_name,
                description=description,
                setup_kind=setup_kind,
                results_monthly=results_monthly,
                results_hourly=results_hourly,
                results_cumulative=results_cumulative,
                results_daily=results_daily,
            )
        else:
            raise ValueError(
                "PostProcessingDataTransfer requires a frozen run_record (PostProcessingInput) when "
                "all_outputs or wrapped_components are non-empty."
            )
