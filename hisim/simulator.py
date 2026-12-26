"""The Simulator class forms the framework for all HiSim simulations.

It iterates over all components in each timestep until convergence and loops over all time steps.
"""
import datetime
import math
import os
import time
from typing import AbstractSet, Any, Callable, ClassVar, Dict, List, Optional, Sequence, Tuple, Type, Union

import numpy as np
import pandas as pd

import hisim.component as cp
import hisim.dynamic_component as dcp
from hisim import log, postprocessingoptions, utils
from hisim.calculation_progress import ProgressEvent, SimulationProgress
from hisim.component_system import AddedSystem, BuiltSystem, SimulationHooks
from hisim.component_wrapper import ComponentWrapper
from hisim.contracts.cost_errors import CostDataError, LifecycleCostEngineError
from hisim.contracts.economics_input import EconomicsInput
from hisim.contracts.port_energies import PortEnergies
from hisim.contracts.run_record import ComponentOutputRecord, PostProcessingInput, RunParameters
from hisim.contracts.setup_kind import SetupKind
from hisim.evaluation_order import EvaluationOrder, evaluation_order_of as _evaluation_order_of, evaluation_positions as _evaluation_positions
from hisim.loadtypes import OutputAggregation
from hisim.postprocessing.postprocessing_datatransfer import PostProcessingDataTransfer
from hisim.preparation.phase import PreparationPhase
from hisim.preparation.store import PreparedSeriesStore
from hisim.result_path_provider import ResultPathProvider
from hisim.simulationparameters import SimulationParameters
from hisim.write_guard import CalculationDirectories

#: What :meth:`Simulator.add_progress_callback` accepts: anything that takes one progress report.
ProgressCallback = Callable[[SimulationProgress], None]


__authors__ = "Noah Pflugradt, Vitor Hugo Bellotto Zago, Maximillian Hillen"
__copyright__ = "Copyright 2020-2022, FZJ-IEK-3"
__license__ = "MIT"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "production"


class Simulator:

    """Core class of HiSim that orchestrates the simulation lifecycle.

    Manages component registration, input/output connections, timestep iteration
    with convergence checking, and the end-of-run handoff across the frozen contract seams:
    after the timestep loop finishes, :meth:`run_all_timesteps` freezes
    :class:`~hisim.contracts.run_record.PostProcessingInput`, invokes AFTER_RUN hooks,
    runs :class:`~hisim.postprocessing.postprocessing_main.PostProcessor` (which returns
    the frozen :class:`~hisim.contracts.port_energies.PortEnergies`), and then—when
    lifecycle costs were requested—freezes :class:`~hisim.contracts.economics_input.EconomicsInput`
    and invokes the lifecycle cost engine directly via :meth:`compute_lifecycle_costs`.
    """

    #: The order in which the kinds of components are evaluated within a pass (:meth:`evaluation_positions`): what
    #: reads nothing first, then the controllers from the coordinating level down, so that a command reaches its
    #: device in the same pass, then the devices, and the meters, which nothing reads, last. Each kind is a kind base
    #: class of :mod:`hisim.component` (:class:`hisim.component.ComponentKinds`).
    EVALUATION_ORDER_OF_KINDS: ClassVar[Tuple[Type[cp.Component], ...]] = EvaluationOrder.KINDS

    #: How many passes one time step may take per 60 s of step length before the simulator gives up on it. It is
    #: also the smallest limit: steps of 60 s and shorter get 100 passes, a 900 s step 1500, a 3600 s step 6000.
    #: A loop whose error shrinks by a fixed factor per pass needs a number of passes that grows about linearly with
    #: the step length, because a store is turned over more often in a longer step and contracts more slowly.
    MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH: ClassVar[int] = 100

    #: The pass counter of a time step (0 for the first pass) above which every later pass runs with
    #: ``force_convergence``: controllers then hold their decisions so the physics can settle. The 13th pass is the
    #: first forced one.
    FORCED_CONVERGENCE_AFTER_PASSES: ClassVar[int] = 10

    @utils.measure_execution_time
    def __init__(
        self,
        module_directory: str,
        module_filename: str,
        my_simulation_parameters: Optional[SimulationParameters],
        setup_function: str = "setup_function",
        force_log_connections: bool = False,
        prepared_series: Optional[PreparedSeriesStore] = None,
        hooks: Optional[SimulationHooks] = None,
    ) -> None:
        """Initializes the simulator with module path, parameters, and setup config.

        Args:
            module_directory: Path to the directory containing the simulation module.
            module_filename: Filename of the simulation module.
            my_simulation_parameters: Simulation parameters controlling timesteps,
                duration, etc. May be None if set later via set_simulation_parameter.
            setup_function: Name of the setup function to call within the module.
            force_log_connections: If True, forces logging of component connections.
            prepared_series: The calculation's prepared series, which every added component shares
                (:meth:`add_component`). An energy-system run prepares them before it sizes and hands the store in;
                ``None`` creates an empty one, which :meth:`prepare_series` and :meth:`prepare_calculation` fill.
            hooks: What other layers do before and after the run, such as the post-processing; ``None`` takes the usual ones.
        """

        # When set, the simulation parameters used for this run always log component
        # connections, so component_connections.json is written for post-processing/
        # debugging. Enabled by the Python entry point to mirror the JSON path.
        self._force_log_connections: bool = force_log_connections
        self._simulation_parameters: SimulationParameters
        #: The most passes one time step may take (:meth:`maximum_passes_for_step_length`). It is set from the step
        #: length whenever the simulation parameters are set, so the convergence loop only compares against it.
        self.maximum_passes_per_timestep: int = self.MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH
        #: The passes each time step of the last run took, in step order (:meth:`run_timestep_loop`).
        self.pass_counts: List[int] = []
        if my_simulation_parameters is not None:
            if self._force_log_connections:
                my_simulation_parameters.log_connections = True
            self._simulation_parameters = my_simulation_parameters
            log.current_logger().logging_level = self._simulation_parameters.logging_level
            self.maximum_passes_per_timestep = self.maximum_passes_for_step_length(
                self._simulation_parameters.seconds_per_timestep
            )
        self.register_run_locations()
        self.wrapped_components: List[ComponentWrapper] = []
        self.all_outputs: List[cp.ComponentOutput] = []

        self.setup_function = setup_function
        self.module_filename = module_filename
        self.module_directory = module_directory
        #: Name of the scenario this run represents, carried into post-processing as the
        #: pyam "scenario" column. A Python setup
        #: function sets it on the simulator it is handed (the building-sizer setups write
        #: their scenario hash string here); a declarative run gets the energy-system file's
        #: own ``name``, followed by the option each variant selected when the file has any.
        #: Left empty here, and only here: a run nobody named is named after its module file
        #: by :meth:`prepare_post_processing`, so that no run reaches a scenario evaluation
        #: anonymous and two unnamed runs never merge into one nameless row.
        self.scenario_name: str = ""
        #: One-line description of the run. The Python entry point takes it from the first
        #: line of the setup file — a docstring or a comment, triple quotes stripped — a
        #: declarative run from the energy-system file's ``description`` field, where it
        #: documents the system. Nothing in post-processing has read it since ``scenario.json``
        #: retired with its writer (F-9, 2026-09-18); it is carried, not consumed.
        self.description: str = ""
        #: What the simulated system is (:meth:`declare_setup_kind`): a demo, a residential or a commercial building,
        #: or a plant. ``None`` until the setup declares it, and a run that never declares it is refused before its
        #: first step: the kind selects the setup rules the system waives, and no default stands in for it.
        self.setup_kind: Optional[SetupKind] = None
        self.prepared_series: PreparedSeriesStore = prepared_series if prepared_series is not None else PreparedSeriesStore()
        self.results_data_frame: pd.DataFrame
        self.iteration_logging_path: str = ""
        self.config_dictionary: Dict[str, Any] = {}
        #: Called at the start of the time loop, with every progress message and at its end
        #: (:meth:`add_progress_callback`). Empty unless a caller registers one, and then the loop
        #: behaves and logs exactly as it always did.
        self._progress_callbacks: List[ProgressCallback] = []
        #: The wrapped components in the order a pass evaluates them (:meth:`evaluation_plan`).
        self._evaluation_plan: Optional[List[ComponentWrapper]] = None
        #: Neutral lifecycle hooks installed by the driver (:meth:`set_hooks`); ``None`` falls back to
        #: :meth:`default_hooks`, which refuses an unchecked run unless a driver or test harness installed hooks.
        self._hooks: Optional[SimulationHooks] = hooks

    def set_hooks(self, hooks: SimulationHooks) -> None:
        """Install neutral lifecycle hooks for this simulator run."""
        self._hooks = hooks

    @staticmethod
    def default_hooks() -> Optional[SimulationHooks]:
        """Return fallback lifecycle hooks when none were passed to ``Simulator``; ``None`` by default.

        Drivers install hooks explicitly via ``hooks=`` or :meth:`set_hooks`; ``tests/conftest.py`` overrides
        this method for direct-``Simulator`` unit tests so they remain checked without importing
        ``hisim.setup_rules`` from ``hisim.simulator``.
        """
        return None

    def declare_setup_kind(self, setup_kind: SetupKind) -> None:
        """Declare what the simulated system is; every setup does this once, as the first line of its setup function.

        Example: ``my_sim.declare_setup_kind(SetupKind.RESIDENTIAL)``. A declarative run declares the kind its file
        states. The kind decides which setup rules the run waives (``hisim setup-rules waivers``); nothing checks
        that it fits the system.

        Args:
            setup_kind: The kind of the system.

        Raises:
            TypeError: If the argument is not a ``SetupKind``.
            ValueError: If the setup already declared another kind: a setup has exactly one.
        """
        if not isinstance(setup_kind, SetupKind):
            raise TypeError(f"declare_setup_kind takes a SetupKind, not {setup_kind!r}")
        if self.setup_kind is not None and self.setup_kind != setup_kind:
            raise ValueError(
                f"this setup declared the kind {self.setup_kind.value} already and now declares {setup_kind.value}: a setup has one kind"
            )
        self.setup_kind = setup_kind

    def add_progress_callback(self, callback: ProgressCallback) -> None:
        """Register a callable that is told how far the time loop has come.

        It is called with a :class:`SimulationProgress` once when the loop starts, whenever
        :meth:`show_progress` logs its message (at most once every five seconds) and once when the
        loop ends, before the postprocessing. Nothing is computed for it in between, so a
        registered callback costs the loop nothing beyond the progress message it already logs.
        A callback that raises is logged once and dropped: progress is informational and can
        never fail a simulation.

        Args:
            callback: Takes one :class:`SimulationProgress`; its return value is ignored.
        """
        self._progress_callbacks.append(callback)

    def _notify_progress(self, event: ProgressEvent, timesteps_done: int, eta_seconds: Optional[float]) -> None:
        """Hand one progress report to every registered callback, dropping any that raises."""
        if not self._progress_callbacks:
            return
        progress = SimulationProgress(
            event=event,
            timesteps_done=timesteps_done,
            timesteps=self._simulation_parameters.timesteps,
            seconds_per_timestep=self._simulation_parameters.seconds_per_timestep,
            eta_seconds=eta_seconds,
        )
        for callback in list(self._progress_callbacks):
            try:
                callback(progress)
            except Exception as error:  # pylint: disable=broad-except  # progress never fails a run
                log.warning(f"A progress callback raised and is no longer called: {type(error).__name__}: {error}")
                self._progress_callbacks.remove(callback)

    def set_simulation_parameters(self, my_simulation_parameters: SimulationParameters) -> None:
        """Sets the simulation parameters and the logging level at the same time.

        Args:
            my_simulation_parameters: The simulation parameters to use for this run.
        """
        self._simulation_parameters = my_simulation_parameters
        if self._simulation_parameters is not None:
            if self._force_log_connections:
                self._simulation_parameters.log_connections = True
            log.current_logger().logging_level = self._simulation_parameters.logging_level
            self.maximum_passes_per_timestep = self.maximum_passes_for_step_length(
                self._simulation_parameters.seconds_per_timestep
            )
            self.register_run_locations()

    @classmethod
    def maximum_passes_for_step_length(cls, seconds_per_timestep: int) -> int:
        """Return the most passes one time step of the given length may take before the run aborts.

        The limit is ``MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH`` passes per 60 s of step length, rounded up, and never
        less than that constant: 100 passes at 60 s and below, 102 at 61 s, 1500 at 900 s and 6000 at 3600 s.

        A loop whose error shrinks by a factor per pass needs a number of passes that grows about linearly with the
        step length, so a fixed limit aborts coarse steps that would converge. The limit is computed once, when the
        simulation parameters are set, so the convergence loop does no extra work per pass.

        Args:
            seconds_per_timestep: The step length in seconds.

        Returns:
            The pass limit for one time step.
        """
        passes_for_step_length = math.ceil(cls.MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH * seconds_per_timestep / 60)
        return max(cls.MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH, passes_for_step_length)

    def get_simulation_parameters(self) -> SimulationParameters:
        """Returns the simulation parameters for exporting them to JSON.

        Returns:
            The SimulationParameters instance used by this simulator.
        """
        return self._simulation_parameters

    @property
    def simulation_parameters(self) -> SimulationParameters:
        """The parameters this simulator runs with — the public way to read them.

        A system setup regularly needs a figure the parameters carry, above all the result
        directory the simulator resolved for the run, and had no public accessor phrased as an
        attribute: the reference setups reached into `_simulation_parameters` behind a
        `noqa: SLF001`, which is precisely the habit reference material should not teach.
        Read-only on purpose — `set_simulation_parameters` also adjusts the logging level and the
        connection logging, so assigning the attribute would skip half of what setting the
        parameters means. The object itself is not a copy, so mutating a field on it (as the HPC
        harness does with `result_directory`) still works.
        """
        return self._simulation_parameters

    def add_component(
        self,
        component: cp.Component,
        is_cachable: bool = False,
        connect_automatically: bool = False,
    ) -> None:
        """Adds a component to the simulator and registers its outputs.

        A class without one kind base class and a name added twice are refused when the run starts, with every
        other fault of the components as added (the setup rules ``CB-01`` and ``CB-02``,
        ``hisim/setup_rules/components.py``), not here at the first one.

        Args:
            component: The component instance to add.
            is_cachable: Whether the component's results can be cached.
            connect_automatically: Whether to attempt automatic default connections.

        Raises:
            ValueError: If simulation parameters are not initialized.
        """
        if self._simulation_parameters is None:
            raise ValueError("Simulation Parameters were not initialized")
        # ensure result directory exists before any connect_input calls log to it
        if not self._simulation_parameters.result_directory:
            self.prepare_simulation_directory()
        # hand over the calculation's prepared series
        component.set_prepared_series(self.prepared_series)

        # set the wrapper
        wrap = ComponentWrapper(component, is_cachable, connect_automatically=connect_automatically)
        wrap.register_component_outputs(self.all_outputs, wrapped_components_so_far=self.wrapped_components)
        self.wrapped_components.append(wrap)
        # A plan computed before this component was added would leave it out of every pass.
        self._evaluation_plan = None
        self.config_dictionary[component.component_name] = component.config

    @utils.measure_execution_time
    def connect_all_components(self) -> None:
        """Connects the inputs from every component to the corresponding outputs, and drops a cached evaluation plan.

        The plan reads each component's sources from the outputs its inputs resolved to (:meth:`evaluation_plan`), so
        a plan computed before the inputs were connected would order nothing by the wiring.
        """
        for wrapped_component in self.wrapped_components:
            wrapped_component.connect_inputs(self.all_outputs)
        self._evaluation_plan = None

    def prepare_series(self, configurations: Sequence[Any]) -> None:
        """Runs the preparation phase for the configurations given, filling the simulator's prepared series.

        A Python setup that reads a prepared result before the run calls it before it sizes, as the setups that size a
        battery from the household's yearly electricity do::

            my_sim.prepare_series([my_occupancy_config])

        A configuration prepared already is left as it is, so :meth:`prepare_calculation` prepares only the rest. The
        households the LoadProfileGenerator computes are seeded 1, 2, 3, ... over the whole calculation, so a setup with
        several occupancies hands them over in one call, in the order it adds them. Prepared one by one, both would have
        seed 1; :meth:`prepare_calculation` then refuses the second.

        Args:
            configurations: the configurations to prepare, in the order whose LPG households are numbered.

        Raises:
            ValueError: If simulation parameters are not initialized.
            PreparationPlanError: If the steps cannot be planned.
            PreparationError: If a producer failed, listing every failed request of its kind, or if a configuration
                prepared earlier would now get other numbers.
        """
        # The attribute is only annotated until the parameters are set, so it is read with a default here.
        simulation_parameters = getattr(self, "_simulation_parameters", None)
        if simulation_parameters is None:
            raise ValueError("Simulation Parameters were not initialized")
        PreparationPhase.run(configurations, simulation_parameters, self.prepared_series)

    @utils.measure_execution_time
    def prepare_calculation(self) -> None:
        """Prepares all components for the simulation run.

        First the preparation phase runs for every added component's configuration not yet prepared
        (:meth:`prepare_series`), so each component finds its series in ``i_prepare_simulation``. For each wrapped
        component, if automatic connection is enabled, attempts to
        connect it to matching source components via default connections. Then calls
        `prepare_calculation` on every wrapped component so they can initialise
        internal state before the timestep loop begins.

        Applying a default connection can grow ports: a dynamic component creates the input that
        measures a participant and, where it steers that participant, the output that steers it
        back — which is why those outputs exist only for participants the run actually has. Those
        ports are registered here, while `run_all_timesteps` has still to size its values vector
        from the global output list.
        """
        self.prepare_series([wrapped_component.my_component.config for wrapped_component in self.wrapped_components])
        for wrapped_component in self.wrapped_components:
            # check if component should be connected to default connections automatically
            if wrapped_component.connect_automatically is True:
                self.connect_everything_automatically(
                    source_component_list=[wp.my_component for wp in self.wrapped_components],
                    target_component=wrapped_component.my_component,
                )
                wrapped_component.register_outputs_grown_while_wiring(self.all_outputs)
            wrapped_component.prepare_calculation()

    def process_one_timestep(
        self, timestep: int, previous_stsv: cp.SingleTimeStepValues
    ) -> Tuple[cp.SingleTimeStepValues, int, bool]:
        """Executes one simulation timestep.

        Some components can be connected in a circle.
        To solve the circular dependency, all components have their states restored
        and simulated until their values converge.

        Firstly, their previously converged state is saved as the current timestep state.
        Following up, all components have their states restored and simulated respectively.
        Convergence is dependent on the i_restore and i_simulate of the components and how they
        are connected to each other.

        ``previous_stsv`` is the vector the previous step converged to (all zeros at step 0), so
        the first pass reads the previous step's value from every output computed later in the
        order. It is cloned before the first write and is never changed here.

        Raises:
            ValueError: If the step has not converged after more than
                ``maximum_passes_per_timestep`` passes (:meth:`maximum_passes_for_step_length`); the error is the one
                :meth:`pass_limit_error` builds.
        """

        # Save states of all components
        # Executes save state in the component
        for wrapped_component in self.wrapped_components:
            wrapped_component.save_state()

        continue_calculation = True

        # Creates List with values
        stsv = previous_stsv.clone()
        evaluation_plan = self.evaluation_plan()
        # Creates a buffer List with values
        previous_values = previous_stsv.clone()
        iterative_tries = 0
        force_convergence = False

        # Starts loop
        while continue_calculation:
            # Loops through components
            for wrapped_component in evaluation_plan:
                # Executes restore state for each component
                wrapped_component.restore_state()
                # Executes i_simulate for component
                wrapped_component.calculate_component(timestep, stsv, force_convergence)

            # Stops simulation for too small difference between
            # actual values and previous values
            if stsv.is_close_enough_to_previous(previous_values):
                continue_calculation = False
            if (
                iterative_tries > 2
                and postprocessingoptions.PostProcessingOptions.PROVIDE_DETAILED_ITERATION_LOGGING
                in self._simulation_parameters.post_processing_options
            ):
                myerr = stsv.get_differences_for_error_msg(previous_values, self.all_outputs)
                with open(self.iteration_logging_path, "a", encoding="utf-8") as filestream:
                    filestream.write(myerr + "\n")
            if iterative_tries > self.FORCED_CONVERGENCE_AFTER_PASSES:
                force_convergence = True
            if iterative_tries > self.maximum_passes_per_timestep:
                raise self.pass_limit_error(timestep, stsv, previous_values)
            # Copies actual values to previous variable
            previous_values.copy_values_from_other(stsv)
            iterative_tries += 1

        for wrapped_component in self.wrapped_components:
            wrapped_component.doublecheck(timestep, stsv)
        return (stsv, iterative_tries, force_convergence)

    def pass_limit_error(
        self, timestep: int, stsv: cp.SingleTimeStepValues, previous_values: cp.SingleTimeStepValues
    ) -> ValueError:
        """The error of a time step that has not converged within the pass limit.

        The message names the step, the step length, the limit and every output that still changed on the last pass.
        An engine that replaces :meth:`run_timestep_loop` raises the error this method builds, so a run that stops at
        the pass limit says the same whichever loop ran it.
        """
        list_of_changed_values = stsv.get_differences_for_error_msg(previous_values, self.all_outputs)
        return ValueError(
            f"More than {self.maximum_passes_per_timestep} passes in time step {timestep} "
            f"({self._simulation_parameters.seconds_per_timestep} s steps; the limit is "
            f"{self.MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH} passes per 60 s of step length)\n"
            f"{list_of_changed_values}"
        )

    @staticmethod
    def evaluation_positions(
        kinds: Sequence[Type[cp.Component]], sources: Sequence[AbstractSet[int]]
    ) -> EvaluationOrder:
        """Return the positions of components in the order a pass evaluates them, from their kinds and their wiring.

        The components are evaluated kind by kind, in :attr:`EVALUATION_ORDER_OF_KINDS`. Components of one kind keep
        the order they were added in, with two exceptions. An L2 controller that reads another L2 controller's output
        comes after it (:class:`hisim.evaluation_order.L2Order`). Among the physics, every device an L1 controller
        commands goes before the other physics the controller reads (:class:`hisim.evaluation_order.PhysicsOrder`).
        For example, the kinds (physics, L1 controller, data source, physics) without wiring give the positions
        (2, 1, 0, 3): the data source, the controller, then the two devices in their order. If the controller at 1
        commands the device at 3 and reads the one at 0, the positions are (2, 1, 3, 0). The kinds (L2, L2) where the
        first reads the second give (1, 0).

        Why: a controller evaluated after its device would pair the device's answer to its previous command with its
        newer one, and one whose store is evaluated before its device pairs the device's report with the store's
        answer of the pass before; an iteration that pairs them so can circle its fixed point instead of settling. An
        L2 signal read by another L2 controller, such as the energy manager's raise the heating curve applies, reaches
        the reader, and through it the L1 controllers, in the same pass.

        Args:
            kinds: The kind base class of every component (:meth:`hisim.component.ComponentKinds.of`), in the order
                the components were added.
            sources: For every component, the positions of the components whose outputs feed its inputs.

        Returns:
            The positions into ``kinds`` in evaluation order, the physics positions whose constraints form a cycle
            and the L2 positions that read one another in a cycle, both of which keep the order they were added in.

        Every kind must be one of :attr:`EVALUATION_ORDER_OF_KINDS`; a run refuses a component of another kind before
        its first step (the setup rule ``CB-11``, ``hisim/setup_rules/components.py``).

        Raises:
            ValueError: If ``kinds`` and ``sources`` differ in length.
        """
        return _evaluation_positions(kinds, sources)

    @staticmethod
    def evaluation_order_of(components: Sequence[cp.Component]) -> EvaluationOrder:
        """Return the positions of the components in the order a pass evaluates them, from their kinds and their wiring.

        The kinds are looked up with :meth:`hisim.component.ComponentKinds.of`; a component's sources are the positions
        of the components whose outputs its inputs resolved to, so an input that stayed unconnected (an optional one,
        or one the parameters allow to stay unconnected) adds no ordering constraint, and neither does an input that
        resolved to an output no component of the list owns (the setup rule ``CB-10`` refuses such an input before
        the first step). For example, a hot-water tank, its boiler and the boiler's controller, added in that order and
        wired, give the positions (2, 1, 0). Both the plan of a run and the setup rules of the evaluation order read
        it, so that the order a run uses and the cycles the rules report cannot disagree.

        Args:
            components: The components, in the order they were added.

        Returns:
            The evaluation order of :meth:`evaluation_positions`, with the physics and L2 cycles.

        Raises:
            ComponentKindNotDeclaredError: If a component's class inherits no kind base class, or more than one.
        """
        return _evaluation_order_of(components)

    def evaluation_plan(self) -> List[ComponentWrapper]:
        """Return the wrapped components in the order a pass evaluates them.

        Computed once, at the first time step, from the kinds and the resolved wiring (:meth:`evaluation_order_of`).
        For example, a setup that adds a hot-water tank, its boiler and the boiler's controller gets the plan
        controller, boiler, tank. Only the order of evaluation changes: the components, their outputs and the result
        columns keep the order they were added in. A group of physics components whose constraints form a cycle, or
        of L2 controllers that read one another in a cycle, is evaluated as one block in the order it was added in;
        the setup rules ``CB-12`` and ``CB-13`` (``hisim/setup_rules/components.py``) log a warning naming its
        components before the first step. Only a member of such a group waits for a component evaluated after it.

        Returns:
            The wrapped components in evaluation order; the same list on every later call until a component is added
            or the inputs are connected (:meth:`add_component` and :meth:`connect_all_components` drop the plan).
        """
        if self._evaluation_plan is None:
            order = self.evaluation_order_of([wrapped_component.my_component for wrapped_component in self.wrapped_components])
            self._evaluation_plan = [self.wrapped_components[position] for position in order.positions]
        return self._evaluation_plan

    def prepare_simulation_directory(self):
        """Prepares the simulation directory, creating it if necessary.

        If no result directory is set, uses one from ResultPathProvider or
        builds a flat result path.

        When several simulations run in one process outside a CalculationScope, a second run
        would otherwise find the first run's simulator-derived directory still configured on the
        ambient provider and adopt it — silently overwriting the first run's artifacts. A
        configuration the provider marks as simulator-derived therefore belongs to a previous
        ``Simulator`` and is dropped here, while a directory a caller chose deliberately (a test,
        the HPC harness, RenoVisor) is still honoured as it always was.

        Raises:
            ValueError: If the result path provider does not return a directory.
        """

        if (
            self._simulation_parameters.result_directory is None
            or len(self._simulation_parameters.result_directory) == 0
            or self._simulation_parameters.result_directory == ""
        ):
            provider = ResultPathProvider.current()
            if provider.configured_by_simulator:
                # Left over from an earlier in-process run: it names that run's setup module and
                # carries that run's timestamp. Dropping the instance also refreshes the timestamp.
                log.information(
                    "Discarding the result path of a previous in-process simulation run "
                    f"({provider.get_result_directory_name()}); this run "
                    "derives its own."
                )
                provider = ResultPathProvider.reset_current()
            # check if result path is already set somewhere manually
            result_directory = provider.claim_fresh_directory(self.describe_as_claimant())
            if result_directory is not None:
                self._simulation_parameters.result_directory = result_directory
                log.information(
                    f"Using result directory: {self._simulation_parameters.result_directory} which is set manually."
                )
            else:
                # if not, build a flat result path itself; claiming it makes it unique even for two
                # runs of the same module started within the same second
                provider.configure_for_simulator_run(
                    module_directory=self.module_directory, model_name=self.module_filename
                )
                result_directory = provider.claim_fresh_directory(self.describe_as_claimant())
                if result_directory is None:
                    raise ValueError("Result path provider did not return a result directory.")
                self._simulation_parameters.result_directory = result_directory
                log.information(
                    f"Using result directory:  {self._simulation_parameters.result_directory}"
                    + " which is set by the simulator."
                )

        # The directory is the calculation's own; the calculation's registry lists it from here on.
        self.register_run_locations()
        if not os.path.isdir(self._simulation_parameters.result_directory):
            os.makedirs(self._simulation_parameters.result_directory, exist_ok=True)

        self.iteration_logging_path = os.path.join(
            self._simulation_parameters.result_directory, "Detailed_Iteration_Log.txt"
        )

    def describe_as_claimant(self) -> str:
        """Name this simulator for the refusal of a second result directory in one calculation."""
        return f"the simulator {id(self):#x} of '{self.module_directory}/{self.module_filename}'"

    def register_run_locations(self) -> None:
        """Register where this simulation writes -- its result and cache directories -- with the calculation.

        The registry is the running calculation's :class:`hisim.write_guard.CalculationDirectories`;
        outside a calculation (:class:`hisim.calculation_scope.CalculationScope`) this does nothing.
        Called whenever the parameters that decide those locations are set or the result directory
        is resolved, because a Python setup may replace the parameters after the simulator exists.
        (Building the parameters' :class:`~hisim.caching.locations.CacheLocations` registers the
        cache directories itself.)
        """
        parameters = getattr(self, "_simulation_parameters", None)
        if parameters is None:
            return
        parameters.cache_locations()
        if parameters.result_directory:
            CalculationDirectories.register_result_directory(parameters.result_directory)

    def added_system(self) -> AddedSystem:
        """Return the components as they were added, the subject of the setup rules a run checks before it prepares anything.

        Example: a setup that added a weather and a building gives both components, their registered outputs and the
        post-processing options of the parameters, for instance ``COMPUTE_LIFECYCLE_COSTS``, which the cost rules
        ``CB-08`` and ``CB-09`` read.
        """
        options = self._simulation_parameters.post_processing_options if self._simulation_parameters is not None else []
        return AddedSystem(
            components=tuple(wrapped.my_component for wrapped in self.wrapped_components),
            outputs=tuple(self.all_outputs),
            post_processing_options=tuple(options),
            duration=self._simulation_parameters.duration if self._simulation_parameters is not None else datetime.timedelta(0),
        )

    def built_system(self) -> BuiltSystem:
        """Return the components with their inputs connected, the subject of the setup rules a run checks before its first step.

        Example: after :meth:`prepare_calculation` and :meth:`connect_all_components`, the components in the order
        added, every registered output including those a dynamic component grew while it was connected, and the names
        of the components added with ``connect_automatically=True``.
        """
        return BuiltSystem(
            components=tuple(wrapped.my_component for wrapped in self.wrapped_components),
            outputs=tuple(self.all_outputs),
            connects_automatically=frozenset(
                wrapped.my_component.component_name for wrapped in self.wrapped_components if wrapped.connect_automatically
            ),
        )

    # @profile
    # @utils.measure_execution_time
    def run_all_timesteps(self) -> None:
        """Performs all timesteps and saves results for post-processing.

        The setup rules of the build stage run twice (``hisim/setup_rules/``): on the components as added, first thing,
        and on the connected components, before the first step.

        Raises:
            ValueError: If simulation parameters are not initialized, or post-processing data transfer is None.
            UndeclaredSetupKindError: If the setup declared no kind (:meth:`declare_setup_kind`), first thing.
            SetupRuleViolation: Listing every fault of the rules of the components as added, first thing: no
                component or no output, a class without one kind, a name added twice, and, when lifecycle costs were
                requested, a class that declares no ``cost_relevance`` (an ``UndeclaredCostRelevanceError`` when only
                that rule found faults) or a ``PRICED`` class nothing can describe (an ``UnpriceableComponentError``).
                Then, before the first step, listing every fault of the build rules of the connected system; a
                ``FluidLoopWiringError`` when only the fluid-loop rules found faults, an ``EnergyPortWiringError`` when
                only the energy-port rules did.
        """
        # Error Tests
        # Test if all parameters were initialized
        if self._simulation_parameters is None:
            raise ValueError("Simulation Parameters were not initialized")

        # The lifecycle hooks check the components as added before anything is prepared; a run without hooks
        # fails loudly so setup rules are never silently bypassed.
        hooks = self._hooks if self._hooks is not None else self.default_hooks()
        if hooks is None:
            raise RuntimeError(
                "Simulator.run_all_timesteps() requires SimulationHooks installed by a driver "
                "(such as build_energy_system / run_energy_system) or passed explicitly "
                "(pass hooks=SimulationHooks.unchecked() to opt out of setup rules)."
            )
        hooks.on_system_added(self.added_system(), self.setup_kind)

        # prepare logging and simulation directory
        self.prepare_simulation_directory()
        log.current_logger().setup(self._simulation_parameters.result_directory)

        flagfile = os.path.join(self._simulation_parameters.result_directory, "finished.flag")
        if self._simulation_parameters.skip_finished_results and os.path.exists(flagfile):
            log.warning(f"Found {flagfile}. This calculation seems finished. Quitting.")
            return
        # Starts time counter
        start_counter = time.perf_counter()
        self.register_run_locations()
        self.prepare_calculation()
        # Connects all components
        self.connect_all_components()
        # The lifecycle hooks check the built system before the first step.
        hooks.on_system_built(self.built_system(), self.setup_kind)
        log.information(
            f"finished connecting all components. A total of {len(self.wrapped_components)} "
            f"components were defined. They have a total of {len(self.all_outputs)} outputs."
        )
        # The call recorder, only when the parameters ask for it (SimulationParameters.component_trace); an untraced run
        # never imports it. The traces are closed also when the loop raises, so the run that fails, the one most worth
        # tracing, leaves readable traces, marked as ending early.
        traces = None
        if self._simulation_parameters.component_trace is not None:
            from hisim.component_trace import ComponentTrace  # pylint: disable=import-outside-toplevel

            traces = ComponentTrace.install(self, self._simulation_parameters.component_trace)
        loop_completed = False
        try:
            log.information(f"Starting simulation for year {self._simulation_parameters.year}")
            log.information(f"Starting simulation for {self._simulation_parameters.timesteps} timesteps")
            self._notify_progress(ProgressEvent.LOOP_START, 0, None)
            all_result_lines, self.pass_counts = self.run_timestep_loop()
            loop_completed = True
        finally:
            if traces is not None:
                traces.close(complete=loop_completed)
        self.log_pass_count_summary(
            sum(1 for passes in self.pass_counts if passes > self.MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH),
            max(self.pass_counts, default=0),
        )
        # The loop is done; what follows, up to the finished flag, is postprocessing.
        self._notify_progress(ProgressEvent.LOOP_END, self._simulation_parameters.timesteps, 0.0)
        postprocessing_datatransfer = self.prepare_post_processing(all_result_lines, start_counter)
        if postprocessing_datatransfer is None:
            raise ValueError("postprocessing_datatransfer was none")
        # AFTER_RUN hooks judge the results before post-processing writes any files, even when no post-processing
        # option is enabled.
        energy_balance = hooks.on_results_ready(postprocessing_datatransfer)
        if (
            postprocessingoptions.PostProcessingOptions.COMPUTE_KPIS
            in self._simulation_parameters.post_processing_options
        ):
            self.freeze_component_kpis(postprocessing_datatransfer)
        log.information("Starting postprocessing")

        from hisim.postprocessing import postprocessing_main as pp  # pylint: disable=import-outside-toplevel

        my_post_processor = pp.PostProcessor()
        port_energies = my_post_processor.run(ppdt=postprocessing_datatransfer, energy_balance=energy_balance)
        if postprocessingoptions.PostProcessingOptions.requests_lifecycle_costs(
            self._simulation_parameters.post_processing_options
        ):
            try:
                economics_input = self.freeze_economics_input(
                    run_record=postprocessing_datatransfer.run_record,
                    port_energies=port_energies,
                )
            except CostDataError:
                raise
            except Exception as err:  # pylint: disable=broad-except
                if postprocessing_datatransfer.run_record.run_parameters.lifecycle_costs_required:
                    raise LifecycleCostEngineError(err) from err
                log.error(f"Lifecycle cost engine failed (every other result is written): {err}")
            else:
                self.compute_lifecycle_costs(economics_input)
                if postprocessingoptions.PostProcessingOptions.PLOT_SYSTEM_OVERVIEW in self._simulation_parameters.post_processing_options:
                    from hisim.postprocessing.overview_charts.runner import generate_economics_overview_from_directory  # pylint: disable=import-outside-toplevel

                    generate_economics_overview_from_directory(self._simulation_parameters.result_directory)
        for wrapped_component in self.wrapped_components:
            wrapped_component.clear()
        del all_result_lines
        del postprocessing_datatransfer
        del my_post_processor
        log.information("Finished postprocessing")
        with open(flagfile, "a", encoding="utf-8") as filestream:
            filestream.write("finished")

    def run_timestep_loop(self) -> Tuple[Sequence[Sequence[float]], List[int]]:
        """Run every time step of the simulation and return the result rows and the passes each step took.

        All values start at zero for the first step only; every later step starts from the values the step before it
        converged to (the warm start). A progress message is logged at most every 5 s of wall time
        (:meth:`show_progress`). An engine may replace this method on the instance. It must then give the same rows
        and pass counts and raise :meth:`pass_limit_error` for a step over its limit, so that nothing after the loop
        can tell which loop ran.

        Returns:
            One row of values per time step, in the order of ``all_outputs``, and the number of passes of each step.

        Raises:
            ValueError: If a step does not converge within the pass limit (:meth:`process_one_timestep`).
        """
        all_result_lines: List[Sequence[float]] = []
        pass_counts: List[int] = []
        lastmessage = datetime.datetime.now()
        last_step: int = 0
        starttime = datetime.datetime.now()
        total_iteration_tries_since_last_msg = 0
        stsv = cp.SingleTimeStepValues(len(self.all_outputs))
        for step in range(self._simulation_parameters.timesteps):
            (
                resulting_stsv,
                iteration_tries,
                force_convergence,
            ) = self.process_one_timestep(step, stsv)
            # Warm start: the next step's first pass reads the values this step converged to, so a
            # component that reads an output computed later in the order sees the previous step's
            # value on that pass instead of 0. No copy is needed: process_one_timestep clones its
            # argument before it writes, so the values appended below are never changed afterwards.
            stsv = resulting_stsv
            total_iteration_tries_since_last_msg += iteration_tries
            pass_counts.append(iteration_tries)
            all_result_lines.append(resulting_stsv.values)
            del resulting_stsv
            elapsed = datetime.datetime.now() - lastmessage
            if elapsed.total_seconds() > 5 and step != 0:
                lastmessage = self.show_progress(
                    starttime,
                    step,
                    total_iteration_tries_since_last_msg,
                    last_step,
                    force_convergence,
                )
                last_step = step
                total_iteration_tries_since_last_msg = 0
        return all_result_lines, pass_counts

    def log_pass_count_summary(self, steps_above_minimum_pass_limit: int, largest_pass_count: int) -> None:
        """Log one line on how many passes the time steps of the run needed.

        The line names the number of steps that needed more than ``MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH`` passes,
        the largest pass count of any step and the run's pass limit, for example "Pass counts: 3 of 96 time steps
        needed more than 100 passes; the largest pass count was 414 (the limit is 1500 passes at 900 s steps)." It
        is a warning when any step needed more than 100 passes, and information otherwise.

        The limit grows with the step length, so a coarse run can converge on steps that a 60 s run would abort;
        the line shows how close the run came to its limit and how often it needed more than a 60 s step may take.

        Args:
            steps_above_minimum_pass_limit: The number of time steps that needed more than 100 passes.
            largest_pass_count: The largest number of passes any time step needed.
        """
        message = (
            f"Pass counts: {steps_above_minimum_pass_limit} of {self._simulation_parameters.timesteps} time steps "
            f"needed more than {self.MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH} passes; the largest pass count was "
            f"{largest_pass_count} (the limit is {self.maximum_passes_per_timestep} passes at "
            f"{self._simulation_parameters.seconds_per_timestep} s steps)."
        )
        if steps_above_minimum_pass_limit > 0:
            log.warning(message)
        else:
            log.information(message)

    @utils.measure_execution_time
    def prepare_post_processing(self, all_result_lines, start_counter):
        """Assembles simulation results into a DataFrame and prepares data for post-processing.

        Builds a pandas DataFrame from simulation outputs, assigns a datetime index from the
        simulation's start date and timestep size, one entry per row, and optionally computes monthly, daily,
        hourly, and cumulative aggregations: all four for the monthly and scenario-evaluation
        options, only the cumulative one (the sums and means over the run) for
        ``MAKE_NETWORK_CHARTS``. Returns a PostProcessingDataTransfer object containing all
        results and metadata.

        Args:
            all_result_lines: List of result arrays, one per timestep.
            start_counter: High-resolution time from before simulation started, used to compute execution time.

        Returns:
            PostProcessingDataTransfer: Object bundling results, outputs, parameters, and timing for post-processing.
        """
        log.information("Preparing post processing")
        # Prepares the results from the simulation for the post processing. A table without one row per step is
        # refused by the setup rule AR-02 (hisim/setup_rules/results.py), first thing in the post-processing.
        colum_names = []
        if self.setup_function is None:
            raise ValueError("No setup function was set")
        entry: cp.ComponentOutput
        for _index, entry in enumerate(self.all_outputs):
            column_name = entry.get_pretty_name()
            colum_names.append(column_name)
            log.debug(f"Output column: {column_name}")
        self.results_data_frame = pd.DataFrame(data=all_result_lines, columns=colum_names)
        df_index = pd.date_range(
            start=self._simulation_parameters.start_date,
            periods=len(all_result_lines),
            freq=f"{self._simulation_parameters.seconds_per_timestep}s",
        )
        self.results_data_frame.index = df_index
        end_counter = time.perf_counter()
        execution_time = end_counter - start_counter
        log.information(f"Simulation took {execution_time:1.2f}s.")

        if (
                postprocessingoptions.PostProcessingOptions.PLOT_MONTHLY_BAR_CHARTS in self._simulation_parameters.post_processing_options or
                postprocessingoptions.PostProcessingOptions.PREPARE_OUTPUTS_FOR_SCENARIO_EVALUATION in self._simulation_parameters.post_processing_options or
                postprocessingoptions.PostProcessingOptions.EXPORT_MONTHLY_RESULTS in self._simulation_parameters.post_processing_options
        ):
            log.information("Preparing std results for post processing")
            (
                results_merged_cumulative,
                results_merged_monthly,
                results_merged_daily,
                results_merged_hourly,
            ) = self.get_std_results(self.results_data_frame)
        else:
            results_merged_monthly = None
            results_merged_daily = None
            results_merged_hourly = None
            if (
                postprocessingoptions.PostProcessingOptions.MAKE_NETWORK_CHARTS
                in self._simulation_parameters.post_processing_options
            ):
                # The network chart with results labels each connection with its output's sum or mean
                # over the run; only these totals are computed, not the resampled frames.
                log.information("Computing the sums and means over the run for the network charts")
                results_merged_cumulative = self.get_run_totals(self.results_data_frame, self.all_outputs)
            else:
                results_merged_cumulative = None

        # A run nobody named is named after the module it ran: an empty scenario column is a
        # row no scenario evaluation can tell apart from the next unnamed run's.
        scenario_name = self.scenario_name or self.module_filename
        run_record = self.freeze_post_processing_input(
            results=self.results_data_frame,
            execution_time_in_s=execution_time,
            scenario_name=scenario_name,
            results_monthly=results_merged_monthly,
            results_hourly=results_merged_hourly,
            results_cumulative=results_merged_cumulative,
            results_daily=results_merged_daily,
        )
        ppdt = PostProcessingDataTransfer(
            results=self.results_data_frame,
            all_outputs=self.all_outputs,
            simulation_parameters=self._simulation_parameters,
            wrapped_components=self.wrapped_components,
            mode=1,
            setup_function=self.setup_function,
            module_filename=self.module_filename,
            execution_time_in_s=execution_time,
            scenario_name=scenario_name,
            description=self.description,
            setup_kind=self.setup_kind,
            results_monthly=results_merged_monthly,
            results_cumulative=results_merged_cumulative,
            results_hourly=results_merged_hourly,
            results_daily=results_merged_daily,
            run_record=run_record,
        )
        log.information("Finished preparing post processing")
        return ppdt

    def freeze_post_processing_input(
        self,
        *,
        results: pd.DataFrame,
        execution_time_in_s: float,
        scenario_name: str,
        results_monthly: Optional[pd.DataFrame],
        results_hourly: Optional[pd.DataFrame],
        results_cumulative: Optional[pd.DataFrame],
        results_daily: Optional[pd.DataFrame],
    ) -> PostProcessingInput:
        """Freeze the finished run's components, outputs, wiring, and parameters into a :class:`PostProcessingInput`."""
        output_records: Dict[int, ComponentOutputRecord] = {
            id(output): output.to_record() for output in self.all_outputs
        }
        frozen_outputs = tuple(output_records[id(output)] for output in self.all_outputs)
        frozen_components = tuple(
            wrapped.my_component.run_record(output_records=output_records) for wrapped in self.wrapped_components
        )
        return PostProcessingInput(
            results=results,
            outputs=frozen_outputs,
            components=frozen_components,
            run_parameters=RunParameters.from_simulation_parameters(self._simulation_parameters),
            mode=1,
            setup_function=self.setup_function,
            module_filename=self.module_filename,
            execution_time_in_s=execution_time_in_s,
            scenario_name=scenario_name,
            description=self.description,
            setup_kind=self.setup_kind,
            results_monthly=results_monthly,
            results_hourly=results_hourly,
            results_cumulative=results_cumulative,
            results_daily=results_daily,
        )

    def freeze_component_kpis(self, ppdt: PostProcessingDataTransfer) -> None:
        """Compute each live component's KPI entries and freeze them onto ``ppdt.run_record``."""
        kpis_by_component = {
            wrapped.my_component.component_name: tuple(
                wrapped.my_component.component_kpi_entries(
                    all_outputs=self.all_outputs, postprocessing_results=ppdt.results
                )
            )
            for wrapped in self.wrapped_components
        }
        ppdt.run_record = ppdt.run_record.with_component_kpis(kpis_by_component)

    def freeze_economics_input(
        self,
        *,
        run_record: PostProcessingInput,
        port_energies: PortEnergies,
        simulation_parameters: Optional[SimulationParameters] = None,
    ) -> EconomicsInput:
        """Freeze the finished run's component cost declarations, meter flows, and parameters into :class:`EconomicsInput`."""
        params = simulation_parameters if simulation_parameters is not None else self._simulation_parameters
        options = params.post_processing_options
        return EconomicsInput(
            results=run_record.results,
            outputs=run_record.outputs,
            components=tuple(
                wrapped.economics_record(self.all_outputs, run_record.results) for wrapped in self.wrapped_components
            ),
            run_parameters=run_record.run_parameters,
            port_energies=port_energies,
            economic_parameters=getattr(params, "economic_parameters", None),
            economic_context=getattr(params, "economic_context", None),
            generate_report=postprocessingoptions.PostProcessingOptions.LIFECYCLE_COST_REPORT in options,
            audit_heatmap=postprocessingoptions.PostProcessingOptions.LIFECYCLE_COST_AUDIT_HEATMAP in options,
        )

    @staticmethod
    def compute_lifecycle_costs(economics_input: EconomicsInput) -> None:
        """Run the lifecycle cost engine on a frozen :class:`EconomicsInput` with HiSim's failure policy.

        A :class:`~hisim.contracts.cost_errors.CostDataError` always propagates. Any other failure is logged
        and the rest of the run's outputs remain unaffected, unless ``economics_input.run_parameters.lifecycle_costs_required``
        is set (``SimulationParameters.require_lifecycle_costs``), in which case it is re-raised as a
        :class:`~hisim.contracts.cost_errors.LifecycleCostEngineError`.
        """
        log.information("Computing lifecycle costs.")
        start = time.perf_counter()
        try:
            from hisim.economics import bridge as economics_bridge  # pylint: disable=import-outside-toplevel

            economics_bridge.compute_lifecycle_costs(economics_input)
        except CostDataError:
            raise
        except Exception as err:  # pylint: disable=broad-except
            if economics_input.run_parameters.lifecycle_costs_required:
                raise LifecycleCostEngineError(err) from err
            log.error(f"Lifecycle cost engine failed (every other result is written): {err}")
        duration = time.perf_counter() - start
        log.information("Computing lifecycle costs took " + f"{duration:1.2f}s.")

    def show_progress(
        self,
        starttime: datetime.datetime,
        step: int,
        total_iteration_tries: int,
        last_step: int,
        force_covergence: bool,
    ) -> datetime.datetime:
        """Logs a progress message with elapsed time, speed, and time estimate.

        The same estimate goes to every progress callback (:meth:`add_progress_callback`), with
        ``step + 1`` timesteps done, because ``step`` is the index of the timestep just finished.

        Args:
            starttime: When the simulation started.
            step: Current timestep index.
            total_iteration_tries: Convergence iterations since last progress message.
            last_step: Timestep index of the last progress message.
            force_covergence: Whether convergence was forced in the current timestep.

        Returns:
            The current datetime, to use as the timestamp for the next message.
        """
        # calculates elapsed time
        elapsed = datetime.datetime.now() - starttime
        elapsed_minutes, elapsed_seconds = divmod(elapsed.seconds, 60)
        elapsed_seconds_str: str = str(elapsed_seconds).zfill(2)
        # Calculates steps achieved per time duration
        steps_per_second = step / elapsed.total_seconds()
        elapsed_steps: int = step - last_step
        if elapsed_steps == 0:
            average_iteration_tries: float = 1
        else:
            average_iteration_tries = total_iteration_tries / elapsed_steps
        eta_seconds = (self._simulation_parameters.timesteps - step) / steps_per_second
        time_elapsed = datetime.timedelta(seconds=eta_seconds)
        time_left_minutes, time_left_seconds = divmod(time_elapsed.seconds, 60)
        time_left_seconds = str(time_left_seconds).zfill(2)  # type: ignore
        simulation_status = f"Simulating... {(step / self._simulation_parameters.timesteps) * 100:.1f}% "
        simulation_status += f"| Elapsed Time: {elapsed_minutes}:{elapsed_seconds_str} min "
        simulation_status += f"| Speed: {steps_per_second:.0f} step/s "
        simulation_status += f"| Time Left: {time_left_minutes}:{time_left_seconds} min"
        simulation_status += f"| Avg. iterations {average_iteration_tries:.1f}"
        if force_covergence:
            simulation_status += " (forced)"
        log.information(simulation_status)
        self._notify_progress(ProgressEvent.PERIODIC, step + 1, eta_seconds)
        return datetime.datetime.now()

    @utils.measure_execution_time
    def get_std_results(
        self, results_data_frame: pd.DataFrame
    ) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """Converts results into aggregated DataFrames for post-processing.

        Computes the monthly, daily, hourly and cumulative (whole-run) values of every output by the
        output's declared aggregation (:class:`~hisim.loadtypes.OutputAggregation`): ``SUM`` sums
        the time steps of a period, ``MEAN`` averages them, ``LAST`` takes the period's last time
        step (a running total at the end of the month), and ``NONE`` gives NaN, since no aggregate
        of such an output means anything. An output that declares no aggregation follows its unit
        (mean for W, °C, ..., sum for Wh, ...), as all outputs did before outputs declared one.

        The cumulative frame comes from :meth:`get_run_totals`, which a run with only
        ``MAKE_NETWORK_CHARTS`` calls on its own.

        When the simulation already runs on hourly time steps, the hourly frame is the time series
        itself, for every output: nothing is aggregated, so nothing is left out either.

        Args:
            results_data_frame: DataFrame with raw per-timestep simulation results.

        Returns:
            A tuple of (cumulative, monthly, daily, hourly) DataFrames.
        """
        use_hourly_resample = self._simulation_parameters.seconds_per_timestep != 3600

        # Split the columns once by aggregation and resample each group in a single call
        # instead of once per column (GitLab #1687). Selection and recombination are
        # positional (``iloc``) so the result is independent of column-label uniqueness.
        column_count = len(results_data_frame.columns)
        indices_by_aggregation: Dict[OutputAggregation, List[int]] = {
            aggregation: [i for i in range(column_count) if self.all_outputs[i].aggregation == aggregation]
            for aggregation in OutputAggregation
        }
        frames_by_aggregation: Dict[OutputAggregation, pd.DataFrame] = {
            aggregation: results_data_frame.iloc[:, indices]
            for aggregation, indices in indices_by_aggregation.items()
        }
        group_sizes = ", ".join(
            f"{len(indices)} {aggregation.value}" for aggregation, indices in indices_by_aggregation.items()
        )
        log.debug(f"get_std_results: {group_sizes} of {column_count} columns")

        def _resample_group(frame: pd.DataFrame, freq: str, aggregation: OutputAggregation) -> pd.DataFrame:
            # resample on a column-less frame is valid but pointless; skip it to
            # avoid creating a spurious (empty) index that misaligns on concat.
            if frame.shape[1] == 0:
                return pd.DataFrame(columns=frame.columns)
            if aggregation == OutputAggregation.NONE:
                period_index = frame.iloc[:, :1].resample(freq).last().index
                return pd.DataFrame(np.nan, index=period_index, columns=frame.columns)
            return frame.resample(freq).agg(aggregation.value)

        def _aggregate(freq: str) -> List[pd.DataFrame]:
            return [_resample_group(frame, freq, aggregation) for aggregation, frame in frames_by_aggregation.items()]

        # Recombine the groups in the original column order. After the concat the columns
        # sit group by group, so map every original index back to its concatenated position
        # and select positionally.
        concatenated_order = [index for indices in indices_by_aggregation.values() for index in indices]
        position_in_combined = {original_index: position for position, original_index in enumerate(concatenated_order)}
        reorder = [position_in_combined[original_index] for original_index in range(column_count)]

        def _combine_in_order(group_frames: List[pd.DataFrame]) -> pd.DataFrame:
            return pd.concat(group_frames, axis=1).iloc[:, reorder]

        results_merged_monthly = _combine_in_order(_aggregate("ME"))
        results_merged_daily = _combine_in_order(_aggregate("D"))
        if use_hourly_resample:
            results_merged_hourly = _combine_in_order(_aggregate("60min"))
        else:
            # No resampling needed when the simulation already runs on an hourly grid.
            results_merged_hourly = results_data_frame

        results_merged_cumulative = Simulator.get_run_totals(results_data_frame, self.all_outputs)

        return (
            results_merged_cumulative,
            results_merged_monthly,
            results_merged_daily,
            results_merged_hourly,
        )

    @staticmethod
    def get_run_totals(results_data_frame: pd.DataFrame, all_outputs: List[cp.ComponentOutput]) -> pd.DataFrame:
        """Reduce every result column to one value over the whole run, by the output's declared aggregation.

        Each column is reduced by :meth:`aggregate_whole_run` with its output's
        :class:`~hisim.loadtypes.OutputAggregation`. Example: a heat pump's electricity in kWh per
        timestep (``SUM``) sums to the kWh of the run, its flow temperature in °C (``MEAN``) gives the
        mean temperature, a meter's running total (``LAST``) its final reading and a controller mode
        (``NONE``) NaN. The network chart with results labels each connection with this value, and the
        scenario evaluation exports it; :meth:`get_std_results` returns it as its first frame. It is one
        reduction per column (15 ms for a year at 15 minutes with 158 outputs), so a run that needs only
        the totals does not pay for the hourly, daily and monthly resamples.

        Args:
            results_data_frame: The per-timestep results, one column per output.
            all_outputs: The outputs in the order of the columns; their aggregations choose the reduction.

        Returns:
            A one-row DataFrame with the columns of ``results_data_frame``, in the same order.
        """
        # Kept per column so the dict-keyed column order is the original one.
        cumulative_data: Dict[Any, Any] = {}
        for i, column_name in enumerate(results_data_frame.columns):
            cumulative_data[column_name] = Simulator.aggregate_whole_run(
                results_data_frame.iloc[:, i], all_outputs[i].aggregation
            )
        return pd.DataFrame([cumulative_data])

    @staticmethod
    def aggregate_whole_run(column: pd.Series, aggregation: OutputAggregation) -> float:
        """Return the value of one output over the whole run, by its aggregation.

        Example: a power in W (``MEAN``) gives its mean, an energy in Wh (``SUM``) its total, a
        running total (``LAST``) its final value, and a controller state (``NONE``) NaN.

        Args:
            column: The output's time series.
            aggregation: How the output's time steps are combined.

        Returns:
            The run value.
        """
        if aggregation == OutputAggregation.SUM:
            return float(column.sum())
        if aggregation == OutputAggregation.MEAN:
            return float(column.mean())
        if aggregation == OutputAggregation.LAST:
            return float(column.iloc[-1])
        return float("nan")

    def connect_everything_automatically(
        self,
        source_component_list: Union[List[cp.Component], List[dcp.DynamicComponent]],
        target_component: Union[cp.Component, dcp.DynamicComponent],
    ) -> None:
        """Connects a target component to source components via its default connections, static and dynamic.

        A static default connection names a source class and wires its outputs into the target's named inputs. A
        dynamic component also says what it reads of each source through the inputs it grows
        (``default_connections_for``): the declarations for the source's class, or, for the electricity meter, every
        electricity port the source declares. A component may declare both: the building reads the weather and the
        occupancy by name and grows an input for every device that releases heat into its heated zone. Each kind is
        applied to the sources it names; a component never reads its own outputs.

        A target that declares no default connections, or none from any source of the run, is
        connected to nothing here; the setup rule ``CB-07`` (``hisim/setup_rules/components.py``)
        refuses it before the first step. If more than one source of a class matches a static
        default connection, applying them all would let the last source overwrite the earlier ones
        on the same target inputs, so the ambiguity is refused rather than silently resolved.

        Args:
            source_component_list: Candidate source components to connect from, in the order of the run.
            target_component: The component whose default connections to resolve.

        Raises:
            TypeError: If target_component is not a Component or DynamicComponent.
            ValueError: If more than one source component matches one class-keyed default connection.
        """
        if not isinstance(target_component, cp.Component):
            raise TypeError(
                f"Type {type(target_component)} of target_component should be Component or Dynamic Component."
            )
        target_default_connection_dict: Dict[str, List[cp.ComponentConnection]] = target_component.default_connections
        matches_by_class: Dict[str, List[cp.Component]] = {}
        for source_component in source_component_list:
            source_classname = source_component.get_classname()
            if source_classname in target_default_connection_dict:
                matches_by_class.setdefault(source_classname, []).append(source_component)
        for source_classname, matching_sources in matches_by_class.items():
            if len(matching_sources) <= 1:
                continue
            source_names = ", ".join(sorted(source.component_name for source in matching_sources))
            target_inputs = sorted(
                {connection.target_input_name for connection in target_default_connection_dict[source_classname]}
            )
            raise ValueError(
                f"Ambiguous automatic default connections for {target_component.component_name}: "
                f"{len(matching_sources)} components of class '{source_classname}' ({source_names}) "
                f"match its default connections to {target_inputs}. Connecting them all would let one "
                "silently overwrite another. Wire the intended source explicitly and add the target "
                "with connect_automatically=False."
            )
        # go through all registered components; a source whose class the target names is connected
        for source_component in source_component_list:
            if source_component.get_classname() in target_default_connection_dict:
                connections = target_component.get_default_connections(source_component=source_component)
                target_component.connect_with_connections_list(connections=connections)
        if isinstance(target_component, dcp.DynamicComponent):
            self.connect_dynamic_component_automatically(source_component_list, target_component)

    @staticmethod
    def connect_dynamic_component_automatically(
        source_component_list: Union[List[cp.Component], List[dcp.DynamicComponent]],
        target_component: dcp.DynamicComponent,
    ) -> None:
        """Connects a dynamic component to every source it declares dynamic default connections from.

        The dynamic component itself says what it reads of each source (``default_connections_for``): the
        declarations for the source's class, or for the electricity meter every electricity port the source declares,
        or for the building every port of heat released into its heated zone. It never reads its own outputs. Its
        static default connections are applied by :meth:`connect_everything_automatically` before this.

        A target that declares no default connections, or none from any source of the run, is connected to nothing
        here; the setup rule ``CB-07`` (``hisim/setup_rules/components.py``) refuses it before the first step.

        Args:
            source_component_list: Candidate source components to connect from, in the order of the run.
            target_component: The dynamic component whose default connections to resolve.
        """
        sources = [
            source_component
            for source_component in source_component_list
            if source_component is not target_component and target_component.default_connections_for(source_component)
        ]
        for source_component in sources:
            target_component.connect_with_dynamic_connections_list(
                dynamic_component_connections=target_component.get_dynamic_default_connections(
                    source_component=source_component
                )
            )
