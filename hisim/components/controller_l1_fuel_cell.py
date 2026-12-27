"""L1 controller and explicit state machine for the generic PEM fuel cell."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, unique
from typing import ClassVar, List, NamedTuple, Union, assert_never

from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.component import ComponentInput, ComponentOutput, L1ControllerComponent, SingleTimeStepValues
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset
from hisim.contracts.cost_facts import CostRelevance
from hisim.explicit_state_controller import ExplicitStateController
from hisim.simulationparameters import SimulationParameters


@unique
class FuelCellTargetMode(Enum):
    """Operating regime requested for the fuel cell by the current electrical demand.

    Derived each step from the demand magnitude and the configured output band
    ``[standby_load, min_output, max_output]``.
    """

    #: Demand lies strictly below ``standby_load``.
    OFF = "OFF"
    #: Demand lies in ``[standby_load, min_output)``.
    STANDBY = "STANDBY"
    #: Demand is at or above ``min_output``.
    ON = "ON"


@unique
class FuelCellPhase(Enum):
    """Timerless operating phases of :class:`FuelCellController`.

    Together with :class:`StartingFromOff` and :class:`StartingFromStandby`, these six phases form the
    eight-state tagged union :data:`FuelCellMachineState`. Only the two start-up variants carry a countdown
    timer, so a stale timer cannot exist in any steady or shutdown phase.
    """

    #: Cell is off (mode ``-1``, power target ``0.0`` kW).
    OFF = "OFF"
    #: Cell is held at standby (mode ``0``, power target ``standby_load`` kW).
    STANDBY = "STANDBY"
    #: Cell follows electrical demand within ``[min_output, max_output]`` (mode ``1``).
    ON = "ON"
    #: One-step shutdown transition entered from ``ON`` on an ``OFF`` request (mode ``-1``).
    SWITCHING_OFF = "Switching OFF"
    #: One-step cooldown transition entered from ``ON`` on a ``STANDBY`` request (mode ``0``).
    SWITCHING_STANDBY = "Switching STANDBY"
    #: One-step ramp to ``min_output`` immediately after a cold or warm start completes (mode ``1``).
    STARTING_TO_MIN = "Starting to min"


class StartingFromOff(NamedTuple):
    """Cold-start countdown state before the fuel cell ramps to ``min_output``.

    Carries only the remaining start-up duration so the timer is structurally absent outside active start-up.
    Built as a ``NamedTuple`` rather than a frozen dataclass to keep per-pass ``i_simulate`` allocations small.
    """

    #: Remaining cold-start countdown time until ``STARTING_TO_MIN``, in s (non-negative).
    remaining_start_time_in_seconds: float


class StartingFromStandby(NamedTuple):
    """Warm-start countdown state before the fuel cell ramps to ``min_output``.

    Carries only the remaining start-up duration so the timer is structurally absent outside active start-up.
    Built as a ``NamedTuple`` rather than a frozen dataclass to keep per-pass ``i_simulate`` allocations small.
    """

    #: Remaining warm-start countdown time until ``STARTING_TO_MIN``, in s (non-negative).
    remaining_start_time_in_seconds: float


#: Tagged-union state of the fuel cell controller's state machine.
FuelCellMachineState = Union[FuelCellPhase, StartingFromOff, StartingFromStandby]


class FuelCellDemandEvaluation(NamedTuple):
    """Result of classifying one step's electrical demand against the fuel cell's output band."""

    #: Requested operating regime for the transition function.
    target_mode: FuelCellTargetMode
    #: Demand clipped to the cell's active/standby capability for the step, in kW.
    target_power_in_kilowatt: float
    #: Unserved electrical energy during the step, in kWh.
    energy_not_provided_in_kwh: float


class FuelCellTransition(NamedTuple):
    """Pure output of one transition step of :meth:`FuelCellController.next_state`."""

    #: Next operating state of the controller state machine.
    machine_state: FuelCellMachineState
    #: Increment to apply to the cumulative off-cycle counter (``1`` on ``ON -> SWITCHING_OFF``, else ``0``).
    off_count_increment: int = 0
    #: Increment to apply to the cumulative standby-cycle counter (``1`` on ``ON -> SWITCHING_STANDBY``, else ``0``).
    standby_count_increment: int = 0


class FuelCellCommand(NamedTuple):
    """Power target and activation mode published by :class:`FuelCellController` for one step."""

    #: Electrical power target sent to the fuel cell, in kW.
    power_target_in_kilowatt: float
    #: Discrete activation mode sent to the fuel cell (``-1`` off, ``0`` standby, ``1`` on).
    mode_signal: int


class FuelCellControllerState(NamedTuple):
    """Complete immutable state of :class:`FuelCellController` across timesteps.

    It also carries the command decided for the step, so a forced pass publishes the decision of the last unforced
    pass. A ``NamedTuple`` is cheap to build in every pass.
    """

    #: Current state of the explicit state machine (phase or timed start-up variant).
    machine_state: FuelCellMachineState
    #: Power target and mode signal decided for the step.
    command: FuelCellCommand
    #: Cumulative number of shutdown cycles entered from ``ON``.
    off_count: int = 0
    #: Cumulative number of standby cycles entered from ``ON``.
    standby_count: int = 0
    #: Cumulative electrical energy demand not provided by the fuel cell, in kWh.
    energy_not_provided_in_kwh: float = 0.0


@dataclass_json
@dataclass
class FuelCellControllerConfig(ConfigBase):
    """Output band and start-up times the L1 controller drives one fuel cell within.

    The controller asks the cell for the demand it is handed, clipped into the band
    ``min_output`` … ``max_output``, holds it at ``standby_load`` when the demand falls short
    and counts the warm or cold start time off before it lets the cell produce again. The
    machine it is sized to is :meth:`preset_pem`'s::

        FuelCellControllerConfig.preset_pem("FuelCellController")
    """

    MAIN_CLASS = "hisim.components.controller_l1_fuel_cell.FuelCellController"

    component_id: ComponentID
    #: Nominal electrical output of the controlled cell, in kW.
    nom_output: float = 100.0
    #: Lowest output the cell may be run at, in kW; below it the controller goes to standby.
    min_output: float = 10.0
    #: Highest output the controller asks for, in kW; anything above it is not provided.
    max_output: float = 110.0
    #: Output the cell is held at while it is idle but not switched off, in kW.
    standby_load: float = 10.0
    #: Seconds a warm cell needs before it produces again.
    warm_start_time: float = 70.0
    #: Seconds a cold cell needs before it produces again.
    cold_start_time: float = 1800.0

    def __post_init__(self) -> None:
        """Validate that the output band and start-up times are physically ordered and non-negative.

        Raises:
            ValueError: If ``nom_output`` is not positive, any output or start time is negative,
                or ``standby_load <= min_output <= max_output`` does not hold.
        """
        if self.nom_output <= 0.0:
            raise ValueError(f"nom_output must be positive, got {self.nom_output} kW.")
        if self.standby_load < 0.0:
            raise ValueError(f"standby_load must be non-negative, got {self.standby_load} kW.")
        if self.min_output < self.standby_load:
            raise ValueError(
                f"min_output ({self.min_output} kW) must be >= standby_load ({self.standby_load} kW)."
            )
        if self.max_output < self.min_output:
            raise ValueError(
                f"max_output ({self.max_output} kW) must be >= min_output ({self.min_output} kW)."
            )
        if self.warm_start_time < 0.0:
            raise ValueError(f"warm_start_time must be non-negative, got {self.warm_start_time} s.")
        if self.cold_start_time < 0.0:
            raise ValueError(f"cold_start_time must be non-negative, got {self.cold_start_time} s.")

    @preset(note="the 100 kW PEM cell of generic_fuel_cell")
    @classmethod
    def preset_pem(cls, name: str) -> "FuelCellControllerConfig":
        """The controller of the 100 kW PEM cell, running between 10 and 110 kW.

        The field defaults match :meth:`FuelCellConfig.preset_pem` band for band, with a 10 kW
        standby output and start times of 70 s warm and 1800 s cold. The preset is named after
        that machine rather than ``standard``: the band is the cell's, and the two are meant to
        be read together.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            FuelCellControllerConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))


class FuelCellController(ExplicitStateController[FuelCellControllerState], L1ControllerComponent):
    """L1 state-machine controller that drives one fuel cell across off, standby, start-up, and load-following modes.

    State-machine pattern: :meth:`evaluate_demand` classifies the electrical demand into a :class:`FuelCellTargetMode`
    and computes unserved energy in kWh; :meth:`next_state` advances :data:`FuelCellMachineState` via exhaustive
    ``match`` / ``assert_never``; :meth:`command_for_state` maps the resulting state to its published power target
    and activation mode. The memory is the immutable :class:`FuelCellControllerState`;
    :class:`~hisim.explicit_state_controller.ExplicitStateController` saves and restores it and holds the decision in
    forced passes.

    Transition table (``cold`` = ``cold_start_time * min_output / nom_output``,
    ``warm`` = ``warm_start_time * min_output / nom_output``, ``dt`` = ``seconds_per_timestep``):

    - ``OFF`` / ``SWITCHING_OFF`` + ``OFF | STANDBY`` -> ``OFF``
    - ``OFF`` / ``SWITCHING_OFF`` + ``ON`` -> ``StartingFromOff(cold)``
    - ``StartingFromOff(rem)`` + ``OFF | STANDBY`` -> ``OFF``
    - ``StartingFromOff(rem)`` + ``ON`` -> ``STARTING_TO_MIN`` if ``rem <= dt`` else ``StartingFromOff(rem - dt)``
    - ``STANDBY`` / ``SWITCHING_STANDBY`` + ``OFF`` -> ``OFF``
    - ``STANDBY`` / ``SWITCHING_STANDBY`` + ``STANDBY`` -> ``STANDBY``
    - ``STANDBY`` / ``SWITCHING_STANDBY`` + ``ON`` -> ``StartingFromStandby(warm)``
    - ``StartingFromStandby(rem)`` + ``OFF`` -> ``OFF``
    - ``StartingFromStandby(rem)`` + ``STANDBY`` -> ``STANDBY``
    - ``StartingFromStandby(rem)`` + ``ON`` -> ``STARTING_TO_MIN`` if ``rem <= dt`` else ``StartingFromStandby(rem - dt)``
    - ``STARTING_TO_MIN`` + ``OFF`` -> ``OFF``, + ``STANDBY`` -> ``STANDBY``, + ``ON`` -> ``ON``
    - ``ON`` + ``OFF`` -> ``SWITCHING_OFF`` (``off_count += 1``)
    - ``ON`` + ``STANDBY`` -> ``SWITCHING_STANDBY`` (``standby_count += 1``)
    - ``ON`` + ``ON`` -> ``ON``
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    #: Seconds per hour, used to integrate electrical power deficits in kW into energy in kWh.
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0
    #: Published ``CurrentMode`` signal when the fuel cell is off, shutting down, or cold-starting.
    MODE_OFF: ClassVar[int] = -1
    #: Published ``CurrentMode`` signal when the fuel cell is in standby, switching to standby, or warm-starting.
    MODE_STANDBY: ClassVar[int] = 0
    #: Published ``CurrentMode`` signal when the fuel cell is ramping to minimum output or following load.
    MODE_ON: ClassVar[int] = 1

    # Inputs
    DemandProfile = "DemandProfile"

    # Outputs
    CurrentMode = "CurrentMode"
    PowerTarget = "PowerTarget"
    ShutdownCount = "ShutdownCount"
    StandbyCount = "StandbyCount"
    PowerNotProvided = "PowerNotProvided"
    OffCount = "OffCount"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: FuelCellControllerConfig,
        my_display_config: DisplayConfig | None = None,
    ) -> None:
        """Initialize the fuel cell controller with its output band, channels, and initial ``OFF`` state.

        Args:
            my_simulation_parameters: Simulation timing parameters, providing ``seconds_per_timestep``.
            config: Immutable output-band and start-up configuration of the controlled fuel cell.
            my_display_config: Display metadata for post-processing; defaults to an empty :class:`DisplayConfig`.
        """
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.controllerconfig = config

        self.nom_output = config.nom_output
        self.min_output = config.min_output
        self.max_output = config.max_output
        self.standby_load = config.standby_load
        self.warm_start_time = config.warm_start_time
        self.cold_start_time = config.cold_start_time
        self.warm_start_time_to_min_in_seconds = config.warm_start_time * (config.min_output / config.nom_output)
        self.cold_start_time_to_min_in_seconds = config.cold_start_time * (config.min_output / config.nom_output)

        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        self.demand_profile: ComponentInput = self.add_input(
            self.component_name,
            FuelCellController.DemandProfile,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KILOWATT,
            True,
        )

        self.power_target: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.PowerTarget,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KILOWATT,
            output_description="Power to be generated",
        )

        self.current_mode_fuel_cell: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.CurrentMode,
            lt.LoadTypes.ACTIVATION,
            lt.Units.ANY,
            output_description="current mode of fuel cell",
            aggregation=lt.OutputAggregation.NONE,
        )

        self.shut_down_count: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.ShutdownCount,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="Counts the shut down cycles",
            aggregation=lt.OutputAggregation.LAST,
        )

        self.standby: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.StandbyCount,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="Counts the standby cycles",
            aggregation=lt.OutputAggregation.LAST,
        )

        self.power_not_provided: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.PowerNotProvided,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KWH,
            output_description="Sums up the energy which can not be provided from the system",
            aggregation=lt.OutputAggregation.LAST,
        )

        self.total_off_count: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.OffCount,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="Total count of switching off",
            aggregation=lt.OutputAggregation.LAST,
        )

    def initial_state(self) -> FuelCellControllerState:
        """Return the state before the first step: the fuel cell is off and every counter is zero."""
        return FuelCellControllerState(
            machine_state=FuelCellPhase.OFF,
            command=FuelCellCommand(power_target_in_kilowatt=0.0, mode_signal=self.MODE_OFF),
        )

    @staticmethod
    def evaluate_demand(
        *,
        demand_in_kilowatt: float,
        min_output_in_kilowatt: float,
        max_output_in_kilowatt: float,
        standby_load_in_kilowatt: float,
        seconds_per_timestep: float,
    ) -> FuelCellDemandEvaluation:
        """Return the requested operating regime, clipped power target in kW, and unserved energy in kWh for one step.

        A demand above ``max_output_in_kilowatt`` clips to ``max_output_in_kilowatt`` with regime ``ON`` and books the
        excess as unserved energy; a demand in ``[min_output_in_kilowatt, max_output_in_kilowatt]`` is served in full;
        a demand in ``[standby_load_in_kilowatt, min_output_in_kilowatt)`` requests ``STANDBY`` and books the gap above
        ``standby_load_in_kilowatt``; a demand below ``standby_load_in_kilowatt`` requests ``OFF`` and books the whole
        demand. For example, 120 kW against a 110 kW maximum over 3600 s yields ``ON``, 110 kW, and 10 kWh unserved.

        Scaling the power deficit by ``seconds_per_timestep / 3600`` keeps the cumulative deficit energy independent of
        the simulation timestep length.

        Args:
            demand_in_kilowatt: Non-negative electrical demand magnitude for the step, in kW.
            min_output_in_kilowatt: Minimum operating output of the fuel cell, in kW.
            max_output_in_kilowatt: Maximum operating output of the fuel cell, in kW.
            standby_load_in_kilowatt: Output held during standby, in kW.
            seconds_per_timestep: Duration of the simulation timestep, in s.

        Returns:
            A :class:`FuelCellDemandEvaluation` carrying the requested mode, clipped target power in kW, and unserved
            energy in kWh.

        Raises:
            ValueError: If ``seconds_per_timestep`` is not positive, ``demand_in_kilowatt`` or
                ``standby_load_in_kilowatt`` is negative, or the band thresholds are out of order.
        """
        if seconds_per_timestep <= 0.0:
            raise ValueError(f"seconds_per_timestep must be positive, got {seconds_per_timestep} s.")
        if demand_in_kilowatt < 0.0:
            raise ValueError(f"demand_in_kilowatt must be non-negative, got {demand_in_kilowatt} kW.")
        if standby_load_in_kilowatt < 0.0:
            raise ValueError(f"standby_load_in_kilowatt must be non-negative, got {standby_load_in_kilowatt} kW.")
        if min_output_in_kilowatt < standby_load_in_kilowatt:
            raise ValueError(
                f"min_output_in_kilowatt ({min_output_in_kilowatt} kW) must be >= "
                f"standby_load_in_kilowatt ({standby_load_in_kilowatt} kW)."
            )
        if max_output_in_kilowatt < min_output_in_kilowatt:
            raise ValueError(
                f"max_output_in_kilowatt ({max_output_in_kilowatt} kW) must be >= "
                f"min_output_in_kilowatt ({min_output_in_kilowatt} kW)."
            )

        duration_in_hours = seconds_per_timestep / FuelCellController.SECONDS_PER_HOUR

        if demand_in_kilowatt > max_output_in_kilowatt:
            return FuelCellDemandEvaluation(
                target_mode=FuelCellTargetMode.ON,
                target_power_in_kilowatt=max_output_in_kilowatt,
                energy_not_provided_in_kwh=(demand_in_kilowatt - max_output_in_kilowatt) * duration_in_hours,
            )
        if demand_in_kilowatt >= min_output_in_kilowatt:
            return FuelCellDemandEvaluation(
                target_mode=FuelCellTargetMode.ON,
                target_power_in_kilowatt=demand_in_kilowatt,
                energy_not_provided_in_kwh=0.0,
            )
        if demand_in_kilowatt >= standby_load_in_kilowatt:
            return FuelCellDemandEvaluation(
                target_mode=FuelCellTargetMode.STANDBY,
                target_power_in_kilowatt=standby_load_in_kilowatt,
                energy_not_provided_in_kwh=(demand_in_kilowatt - standby_load_in_kilowatt) * duration_in_hours,
            )
        return FuelCellDemandEvaluation(
            target_mode=FuelCellTargetMode.OFF,
            target_power_in_kilowatt=0.0,
            energy_not_provided_in_kwh=demand_in_kilowatt * duration_in_hours,
        )

    @staticmethod
    def next_state(
        *,
        previous_state: FuelCellMachineState,
        target_mode: FuelCellTargetMode,
        seconds_per_timestep: float,
        cold_start_time_to_min_in_seconds: float,
        warm_start_time_to_min_in_seconds: float,
    ) -> FuelCellTransition:
        """Return the next fuel cell state and cycle-counter increments from the previous state and requested mode.

        An off-side state (``OFF``, ``SWITCHING_OFF``, or ``StartingFromOff``) stays or returns to ``OFF`` on an
        ``OFF`` or ``STANDBY`` request because a cold cell cannot enter warm standby without starting up; an ``ON``
        request from ``OFF`` or ``SWITCHING_OFF`` begins a cold start of ``cold_start_time_to_min_in_seconds`` seconds.
        Symmetrically, ``STANDBY`` and ``SWITCHING_STANDBY`` begin a warm start of ``warm_start_time_to_min_in_seconds``
        seconds on ``ON``. An active start-up counts down by ``seconds_per_timestep`` per step until its remaining time
        is at most ``seconds_per_timestep``, at which point it advances to ``STARTING_TO_MIN`` and on the following
        ``ON`` step reaches ``ON``. Leaving ``ON`` for ``OFF`` or ``STANDBY`` enters the corresponding switching phase
        and increments that cycle counter by ``1``.

        Args:
            previous_state: State at the start of the step.
            target_mode: Operating regime requested by the current demand.
            seconds_per_timestep: Duration of the simulation timestep, in s.
            cold_start_time_to_min_in_seconds: Cold-start countdown duration to minimum output, in s.
            warm_start_time_to_min_in_seconds: Warm-start countdown duration to minimum output, in s.

        Returns:
            A :class:`FuelCellTransition` with the next :data:`FuelCellMachineState` and cycle-count increments.

        Raises:
            ValueError: If ``seconds_per_timestep`` is not positive or any start-up duration is negative.
        """
        if seconds_per_timestep <= 0.0:
            raise ValueError(f"seconds_per_timestep must be positive, got {seconds_per_timestep} s.")
        if cold_start_time_to_min_in_seconds < 0.0:
            raise ValueError(
                f"cold_start_time_to_min_in_seconds must be non-negative, got {cold_start_time_to_min_in_seconds} s."
            )
        if warm_start_time_to_min_in_seconds < 0.0:
            raise ValueError(
                f"warm_start_time_to_min_in_seconds must be non-negative, got {warm_start_time_to_min_in_seconds} s."
            )

        transition: FuelCellTransition
        match previous_state:
            case FuelCellPhase.OFF | FuelCellPhase.SWITCHING_OFF:
                match target_mode:
                    case FuelCellTargetMode.OFF | FuelCellTargetMode.STANDBY:
                        transition = FuelCellTransition(FuelCellPhase.OFF)
                    case FuelCellTargetMode.ON:
                        transition = FuelCellTransition(StartingFromOff(cold_start_time_to_min_in_seconds))
                    case _:
                        assert_never(target_mode)
            case StartingFromOff(remaining_start_time_in_seconds=remaining):
                if remaining < 0.0:
                    raise ValueError(f"remaining_start_time_in_seconds must be non-negative, got {remaining} s.")
                match target_mode:
                    case FuelCellTargetMode.OFF | FuelCellTargetMode.STANDBY:
                        transition = FuelCellTransition(FuelCellPhase.OFF)
                    case FuelCellTargetMode.ON:
                        next_machine_state: FuelCellMachineState = (
                            FuelCellPhase.STARTING_TO_MIN
                            if remaining <= seconds_per_timestep
                            else StartingFromOff(remaining - seconds_per_timestep)
                        )
                        transition = FuelCellTransition(next_machine_state)
                    case _:
                        assert_never(target_mode)
            case FuelCellPhase.STANDBY | FuelCellPhase.SWITCHING_STANDBY:
                match target_mode:
                    case FuelCellTargetMode.OFF:
                        transition = FuelCellTransition(FuelCellPhase.OFF)
                    case FuelCellTargetMode.STANDBY:
                        transition = FuelCellTransition(FuelCellPhase.STANDBY)
                    case FuelCellTargetMode.ON:
                        transition = FuelCellTransition(StartingFromStandby(warm_start_time_to_min_in_seconds))
                    case _:
                        assert_never(target_mode)
            case StartingFromStandby(remaining_start_time_in_seconds=remaining):
                if remaining < 0.0:
                    raise ValueError(f"remaining_start_time_in_seconds must be non-negative, got {remaining} s.")
                match target_mode:
                    case FuelCellTargetMode.OFF:
                        transition = FuelCellTransition(FuelCellPhase.OFF)
                    case FuelCellTargetMode.STANDBY:
                        transition = FuelCellTransition(FuelCellPhase.STANDBY)
                    case FuelCellTargetMode.ON:
                        next_warm_state: FuelCellMachineState = (
                            FuelCellPhase.STARTING_TO_MIN
                            if remaining <= seconds_per_timestep
                            else StartingFromStandby(remaining - seconds_per_timestep)
                        )
                        transition = FuelCellTransition(next_warm_state)
                    case _:
                        assert_never(target_mode)
            case FuelCellPhase.STARTING_TO_MIN:
                match target_mode:
                    case FuelCellTargetMode.OFF:
                        transition = FuelCellTransition(FuelCellPhase.OFF)
                    case FuelCellTargetMode.STANDBY:
                        transition = FuelCellTransition(FuelCellPhase.STANDBY)
                    case FuelCellTargetMode.ON:
                        transition = FuelCellTransition(FuelCellPhase.ON)
                    case _:
                        assert_never(target_mode)
            case FuelCellPhase.ON:
                match target_mode:
                    case FuelCellTargetMode.OFF:
                        transition = FuelCellTransition(FuelCellPhase.SWITCHING_OFF, off_count_increment=1)
                    case FuelCellTargetMode.STANDBY:
                        transition = FuelCellTransition(FuelCellPhase.SWITCHING_STANDBY, standby_count_increment=1)
                    case FuelCellTargetMode.ON:
                        transition = FuelCellTransition(FuelCellPhase.ON)
                    case _:
                        assert_never(target_mode)
            case _:
                assert_never(previous_state)
        return transition

    @staticmethod
    def command_for_state(
        *,
        machine_state: FuelCellMachineState,
        target_power_in_kilowatt: float,
        min_output_in_kilowatt: float,
        standby_load_in_kilowatt: float,
    ) -> FuelCellCommand:
        """Return the electrical power target in kW and discrete mode signal for a controller machine state.

        Off-side states publish ``0.0`` kW and mode ``-1``; standby-side states publish ``standby_load_in_kilowatt``
        and mode ``0``; ``STARTING_TO_MIN`` publishes ``min_output_in_kilowatt`` and mode ``1``; ``ON`` publishes
        ``target_power_in_kilowatt`` and mode ``1``.

        Args:
            machine_state: The controller state after transitioning for the current step.
            target_power_in_kilowatt: Clipped demand target power used when ``machine_state`` is ``ON``, in kW.
            min_output_in_kilowatt: Minimum operating output published during ``STARTING_TO_MIN``, in kW.
            standby_load_in_kilowatt: Standby output published during standby-side states, in kW.

        Returns:
            A :class:`FuelCellCommand` with ``power_target_in_kilowatt`` (kW) and ``mode_signal`` (``-1``, ``0``, or ``1``).
        """
        match machine_state:
            case FuelCellPhase.OFF | FuelCellPhase.SWITCHING_OFF | StartingFromOff():
                return FuelCellCommand(
                    power_target_in_kilowatt=0.0,
                    mode_signal=FuelCellController.MODE_OFF,
                )
            case FuelCellPhase.STANDBY | FuelCellPhase.SWITCHING_STANDBY | StartingFromStandby():
                return FuelCellCommand(
                    power_target_in_kilowatt=standby_load_in_kilowatt,
                    mode_signal=FuelCellController.MODE_STANDBY,
                )
            case FuelCellPhase.STARTING_TO_MIN:
                return FuelCellCommand(
                    power_target_in_kilowatt=min_output_in_kilowatt,
                    mode_signal=FuelCellController.MODE_ON,
                )
            case FuelCellPhase.ON:
                return FuelCellCommand(
                    power_target_in_kilowatt=target_power_in_kilowatt,
                    mode_signal=FuelCellController.MODE_ON,
                )
            case _:
                assert_never(machine_state)

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""

    def decide(
        self, *, timestep: int, stsv: SingleTimeStepValues, state: FuelCellControllerState
    ) -> FuelCellControllerState:
        """Evaluate the electrical demand and return the next machine state, its command and the advanced counters.

        Args:
            timestep: The step; not used.
            stsv: The values of the pass, with the demand in kW.
            state: The state at the start of the step.

        Returns:
            The state of this pass.
        """
        evaluation = self.evaluate_demand(
            demand_in_kilowatt=abs(stsv.get_input_value(self.demand_profile)),
            min_output_in_kilowatt=self.min_output,
            max_output_in_kilowatt=self.max_output,
            standby_load_in_kilowatt=self.standby_load,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
        )
        transition = self.next_state(
            previous_state=state.machine_state,
            target_mode=evaluation.target_mode,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
            cold_start_time_to_min_in_seconds=self.cold_start_time_to_min_in_seconds,
            warm_start_time_to_min_in_seconds=self.warm_start_time_to_min_in_seconds,
        )
        command = self.command_for_state(
            machine_state=transition.machine_state,
            target_power_in_kilowatt=evaluation.target_power_in_kilowatt,
            min_output_in_kilowatt=self.min_output,
            standby_load_in_kilowatt=self.standby_load,
        )
        return FuelCellControllerState(
            machine_state=transition.machine_state,
            command=command,
            off_count=state.off_count + transition.off_count_increment,
            standby_count=state.standby_count + transition.standby_count_increment,
            energy_not_provided_in_kwh=state.energy_not_provided_in_kwh + evaluation.energy_not_provided_in_kwh,
        )

    def publish(self, *, stsv: SingleTimeStepValues, state: FuelCellControllerState) -> None:
        """Write the command and the counters of the state."""
        stsv.set_output_value(self.power_target, state.command.power_target_in_kilowatt)
        stsv.set_output_value(self.current_mode_fuel_cell, state.command.mode_signal)
        stsv.set_output_value(self.power_not_provided, state.energy_not_provided_in_kwh)
        stsv.set_output_value(self.shut_down_count, state.off_count)
        stsv.set_output_value(self.total_off_count, state.off_count)
        stsv.set_output_value(self.standby, state.standby_count)

    def write_to_report(self) -> List[str]:
        """Return report summary lines for the fuel cell controller."""
        return [f"Controller: {self.component_name}"]
