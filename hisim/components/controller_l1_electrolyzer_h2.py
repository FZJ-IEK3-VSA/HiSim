"""L1 controller and explicit state machine for the generic hydrogen electrolyzer."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, unique
from typing import Any, ClassVar, NamedTuple, Union, assert_never

from dataclasses_json import dataclass_json

from hisim import loadtypes as lt, log
from hisim.component import ComponentInput, ComponentOutput, L1ControllerComponent, SingleTimeStepValues
from hisim.components.generic_electrolyzer_h2 import read_electrolyzer_variant
from hisim.config import ComponentID, ConfigBase, DisplayConfig, constructor, preset
from hisim.contracts.cost_facts import CostRelevance
from hisim.explicit_state_controller import ExplicitStateController
from hisim.simulationparameters import SimulationParameters


@unique
class ElectrolyzerTargetMode(Enum):
    """Operating regime requested for the electrolyzer by the current offered electrical load.

    Derived each step from the offered load magnitude and the configured load band
    ``[standby_load, min_load, max_load]``.
    """

    #: Offered load lies strictly below ``standby_load``.
    OFF = "OFF"
    #: Offered load lies in ``[standby_load, min_load)``.
    STANDBY = "STANDBY"
    #: Offered load is at or above ``min_load``.
    ON = "ON"


@unique
class ElectrolyzerPhase(Enum):
    """Timerless operating phases of :class:`ElectrolyzerController`.

    Together with :class:`StartingFromOff` and :class:`StartingFromStandby`, these six phases form the
    eight-state tagged union :data:`ElectrolyzerMachineState`. Only the two start-up variants carry a
    countdown timer, so a stale timer cannot exist in any steady or shutdown phase.
    """

    #: Electrolyzer is off (mode ``-1``, distributed load ``0.0`` kW).
    OFF = "OFF"
    #: Electrolyzer is held at standby (mode ``0``, distributed load ``5 %`` of ``nom_load``).
    STANDBY = "STANDBY"
    #: Electrolyzer follows offered load within ``[min_load, max_load]`` (mode ``1``).
    ON = "ON"
    #: One-step shutdown transition entered from ``ON`` on an ``OFF`` request (mode ``-1``).
    SWITCHING_OFF = "SwitchingOFF"
    #: One-step cooldown transition entered from ``ON`` on a ``STANDBY`` request (mode ``0``).
    SWITCHING_STANDBY = "SwitchingSTANDBY"
    #: One-step ramp to ``min_load`` immediately after a cold or warm start completes (mode ``1``).
    STARTING_TO_MIN = "Startingtomin"


class StartingFromOff(NamedTuple):
    """Cold-start countdown state before the electrolyzer ramps to ``min_load``.

    Carries only the remaining start-up duration so the timer is structurally absent outside active start-up.
    Built as a ``NamedTuple`` rather than a frozen dataclass to keep per-pass ``i_simulate`` allocations small.
    """

    #: Remaining cold-start countdown time until ``STARTING_TO_MIN``, in s (non-negative).
    remaining_start_time_in_seconds: float


class StartingFromStandby(NamedTuple):
    """Warm-start countdown state before the electrolyzer ramps to ``min_load``.

    Carries only the remaining start-up duration so the timer is structurally absent outside active start-up.
    Built as a ``NamedTuple`` rather than a frozen dataclass to keep per-pass ``i_simulate`` allocations small.
    """

    #: Remaining warm-start countdown time until ``STARTING_TO_MIN``, in s (non-negative).
    remaining_start_time_in_seconds: float


#: Tagged-union state of the electrolyzer controller's state machine.
ElectrolyzerMachineState = Union[ElectrolyzerPhase, StartingFromOff, StartingFromStandby]


class ElectrolyzerLoadEvaluation(NamedTuple):
    """Result of classifying one step's offered electrical load against the electrolyzer's load band."""

    #: Requested operating regime for the transition function.
    target_mode: ElectrolyzerTargetMode
    #: Offered load clipped to the electrolyzer's active or standby capability for the step, in kW.
    target_load_in_kilowatt: float
    #: Offered electrical load curtailed during the step because it falls outside the active band, in kW.
    curtailed_load_in_kilowatt: float


class ElectrolyzerTransition(NamedTuple):
    """Pure output of one transition step of :meth:`ElectrolyzerController.next_state`."""

    #: Next operating state of the controller state machine.
    machine_state: ElectrolyzerMachineState
    #: Increment to apply to the cumulative off-cycle counter (``1`` on ``ON -> SWITCHING_OFF``, else ``0``).
    off_count_increment: int = 0
    #: Increment to apply to the cumulative standby-cycle counter (``1`` on ``ON -> SWITCHING_STANDBY``, else ``0``).
    standby_count_increment: int = 0


class ElectrolyzerCommand(NamedTuple):
    """Distributed electrical load and activation mode published by :class:`ElectrolyzerController` for one step."""

    #: Electrical load target sent to the electrolyzer, in kW.
    distributed_load_in_kilowatt: float
    #: Discrete activation mode sent to the electrolyzer (``-1`` off, ``0`` standby, ``1`` on).
    mode_signal: int


class ElectrolyzerControllerState(NamedTuple):
    """Complete immutable state of :class:`ElectrolyzerController` across timesteps.

    The published command is not part of it: it follows from the machine state and the target load
    (:meth:`ElectrolyzerController.command_for_state`), so command and machine state always agree. A ``NamedTuple`` is
    cheap to build in every pass.
    """

    #: Current state of the explicit state machine (phase or timed start-up variant).
    machine_state: ElectrolyzerMachineState
    #: Cumulative number of shutdown cycles entered from ``ON``.
    off_count: int = 0
    #: Cumulative number of standby cycles entered from ``ON``.
    standby_count: int = 0
    #: The offered electricity the band curtailed, summed over all steps, in kWh.
    curtailed_energy_in_kilowatt_hour: float = 0.0
    #: The offered load clipped to the load band, in kW; the electrolyzer gets it while the machine state is ``ON``.
    target_load_in_kilowatt: float = 0.0


@dataclass_json
@dataclass
class ElectrolyzerControllerConfig(ConfigBase):
    """Load band and start-up times the L1 controller drives one electrolyzer within.

    The controller hands the machine whatever load it is offered, clipped into the band
    ``min_load`` … ``max_load``, holds it at ``standby_load`` when the offer falls short and
    counts the warm or cold start time off before it lets the machine produce again. Every
    figure is a property of the machine rather than of the scenario, so a controller is
    usually built from the same manufacturer-table row the electrolyzer itself is built from::

        ElectrolyzerControllerConfig.for_device("L1ElectrolyzerController", "HTecME450")

    :meth:`preset_standard` states a 100 kW machine instead of reading one.
    """

    MAIN_CLASS = "hisim.components.controller_l1_electrolyzer_h2.ElectrolyzerController"

    component_id: ComponentID
    #: Nominal electrical load of the controlled machine, in kW.
    nom_load: float = 100.0
    #: Lowest load the machine may be run at, in kW; below it the controller goes to standby.
    min_load: float = 10.0
    #: Highest load the controller hands over, in kW; anything above it is curtailed.
    max_load: float = 110.0
    #: Load the machine is held at while it is idle but not switched off, in kW.
    standby_load: float = 5.0
    #: Seconds a warm machine needs before it produces again.
    warm_start_time: float = 70.0
    #: Seconds a cold machine needs before it produces again.
    cold_start_time: float = 1800.0

    def __post_init__(self) -> None:
        """Validate that the load band and start-up times are physically ordered and non-negative.

        Allows ``standby_load`` to be ``None`` because five shipped manufacturer-table rows write
        ``standby_load`` as ``null`` and :meth:`for_device` passes that value through unchanged.

        Raises:
            ValueError: If ``nom_load`` is not positive, any load or start time is negative,
                or ``standby_load <= min_load <= max_load`` does not hold.
        """
        if self.nom_load <= 0.0:
            raise ValueError(f"nom_load must be positive, got {self.nom_load} kW.")
        if self.min_load < 0.0:
            raise ValueError(f"min_load must be non-negative, got {self.min_load} kW.")
        if self.standby_load is not None:
            if self.standby_load < 0.0:
                raise ValueError(f"standby_load must be non-negative, got {self.standby_load} kW.")
            if self.min_load < self.standby_load:
                raise ValueError(
                    f"min_load ({self.min_load} kW) must be >= standby_load ({self.standby_load} kW)."
                )
        if self.max_load < self.min_load:
            raise ValueError(f"max_load ({self.max_load} kW) must be >= min_load ({self.min_load} kW).")
        if self.warm_start_time < 0.0:
            raise ValueError(f"warm_start_time must be non-negative, got {self.warm_start_time} s.")
        if self.cold_start_time < 0.0:
            raise ValueError(f"cold_start_time must be non-negative, got {self.cold_start_time} s.")

    @preset(note="a 100 kW machine between 10 and 110 kW")
    @classmethod
    def preset_standard(cls, name: str) -> "ElectrolyzerControllerConfig":
        """The controller of a 100 kW electrolyzer running between 10 and 110 kW.

        The field defaults are that band, a 5 kW standby load and start times of 70 s warm and
        1800 s cold. They are an assumption: no data sheet or standard stands behind them. For a
        real machine use :meth:`for_device`.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            ElectrolyzerControllerConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))

    #: the manufacturer-table fields this controller is built from, checked before any is read.
    TABLE_FIELDS: ClassVar[tuple[str, ...]] = (
        "nom_load",
        "min_load",
        "max_load",
        "standby_load",
        "warm_start_time",
        "cold_start_time",
    )

    @staticmethod
    def read_config(electrolyzer_name: str) -> dict[str, Any]:
        """Returns the manufacturer table's row for that device, refusing a name it does not carry.

        The lookup is the electrolyzer module's own, so the controller and the machine it controls
        accept and refuse exactly the same device names. It used to answer an unknown name with an
        empty dictionary, out of which the zero fallbacks below built a controller whose loads were
        all zero -- a mistyped name ran, and ran an electrolyzer that never left standby.

        Args:
            electrolyzer_name: the device name as written by the setup or the configuration file.

        Returns:
            The row of "Electrolyzer variants" belonging to that device, carrying every field in
            :attr:`TABLE_FIELDS`.

        Raises:
            ValueError: if no device of that name is in the table, or its row lacks one of the
                fields this controller reads.
        """
        return read_electrolyzer_variant(
            electrolyzer_name,
            required_fields=ElectrolyzerControllerConfig.TABLE_FIELDS,
        )

    @constructor(note="the band and start times one device of the manufacturer table states")
    @classmethod
    def for_device(cls, name: str, electrolyzer_name: str) -> "ElectrolyzerControllerConfig":
        """Builds the controller of the machine one row of the manufacturer table describes.

        Both the controller and the electrolyzer it drives are built by naming the same
        device, which is what keeps the band the controller clips to and the band the machine
        accepts from drifting apart::

            ElectrolyzerControllerConfig.for_device("L1ElectrolyzerController", "HTecME450")

        Every field is read straight out of the row, which :meth:`read_config` has already
        checked carries all of them: a table entry missing one is an error naming the field
        and the device, not a load of zero.

        Args:
            name: Instance name of the controller; its ``ComponentID`` is built from it.
            electrolyzer_name: The device name as the manufacturer table spells it, e.g.
                ``"HTecME450"``.

        Returns:
            A fresh configuration of that device's controller; nothing about it is shared with
            any other instance.

        Raises:
            ValueError: If no device of that name is in the table, or its row lacks one of the
                six fields this controller reads.
        """
        row = cls.read_config(electrolyzer_name)
        log.information(f"Electrolyzer config: {row}")
        return cls(
            component_id=ComponentID(name=name),
            nom_load=row["nom_load"],
            min_load=row["min_load"],
            max_load=row["max_load"],
            standby_load=row["standby_load"],
            warm_start_time=row["warm_start_time"],
            cold_start_time=row["cold_start_time"],
        )


class ElectrolyzerController(ExplicitStateController[ElectrolyzerControllerState], L1ControllerComponent):
    """L1 state-machine controller that drives one electrolyzer across off, standby, start-up, and load-following modes.

    State-machine pattern: :meth:`evaluate_load` classifies the offered electrical load into an
    :class:`ElectrolyzerTargetMode` and computes curtailed load in kW; :meth:`next_state` advances
    :data:`ElectrolyzerMachineState` via exhaustive ``match`` / ``assert_never``; :meth:`command_for_state` maps
    the resulting state to its published distributed load and activation mode. The memory is the immutable
    :class:`ElectrolyzerControllerState`; :class:`~hisim.explicit_state_controller.ExplicitStateController` saves and
    restores it and holds the decision in forced passes.

    Transition table (``cold`` = ``cold_start_time * min_load / nom_load``,
    ``warm`` = ``warm_start_time * min_load / nom_load``, ``dt`` = ``seconds_per_timestep``):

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

    # Inputs
    #: The electrical power offered to the electrolyzer, in W; the controller's loads are in kW.
    ProvidedLoadInWatt: str = "ProvidedLoadInWatt"
    #: Watts per kilowatt: the offered power is read in W and compared with the loads in kW.
    WATTS_PER_KILOWATT: ClassVar[float] = 1000.0
    #: Seconds per hour, to turn a power in kW over a step into an energy in kWh.
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0
    #: Fraction of nominal load published as ``DistributedLoad`` while the electrolyzer is in a standby-side state.
    STANDBY_LOAD_FRACTION_OF_NOMINAL: ClassVar[float] = 0.05
    #: Published ``CurrentMode`` signal when the electrolyzer is off, shutting down, or cold-starting.
    MODE_OFF: ClassVar[int] = -1
    #: Published ``CurrentMode`` signal when the electrolyzer is in standby, switching to standby, or warm-starting.
    MODE_STANDBY: ClassVar[int] = 0
    #: Published ``CurrentMode`` signal when the electrolyzer is ramping to minimum load or following load.
    MODE_ON: ClassVar[int] = 1

    # Outputs
    DistributedLoad: str = "DistributedLoad"
    ShutdownCount: str = "ShutdownCount"
    StandbyCount: str = "StandbyCount"
    CurrentMode: str = "CurrentMode"
    CurtailedLoad: str = "CurtailedLoad"
    OffCount: str = "OffCount"

    # A controller decides, it does not convert energy: there is no device behind it to
    # buy or to run, and the indicators of the plant it controls belong to the
    # electrolyzer itself. Declaring that is what lets a setup built from it compute
    # costs and KPIs at all; see Component.MODELS_NO_DEVICE.
    MODELS_NO_DEVICE: ClassVar[bool] = True

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: ElectrolyzerControllerConfig,
        my_display_config: DisplayConfig | None = None,
    ) -> None:
        """Initialize the electrolyzer controller with its load band, channels, and initial ``OFF`` state.

        Args:
            my_simulation_parameters: Simulation timing parameters, providing ``seconds_per_timestep``.
            config: Immutable load-band and start-up configuration of the controlled electrolyzer.
            my_display_config: Display metadata for post-processing; defaults to an empty :class:`DisplayConfig`.

        Raises:
            ValueError: If ``config.standby_load`` is ``None`` (a manufacturer-table row without a standby load
                cannot be simulated by this controller).
        """
        if my_display_config is None:
            my_display_config = DisplayConfig()
        if config.standby_load is None:
            raise ValueError(
                f"ElectrolyzerController '{config.component_id.name}' requires a numeric standby_load, got None."
            )
        self.controllerconfig: ElectrolyzerControllerConfig = config

        self.nom_load: float = config.nom_load
        self.min_load: float = config.min_load
        self.max_load: float = config.max_load
        self.standby_load: float = config.standby_load
        self.warm_start_time: float = config.warm_start_time
        self.cold_start_time: float = config.cold_start_time
        self.warm_start_time_to_min_in_seconds: float = config.warm_start_time * (config.min_load / config.nom_load)
        self.cold_start_time_to_min_in_seconds: float = config.cold_start_time * (config.min_load / config.nom_load)
        self.standby_power_in_kilowatt: float = config.nom_load * self.STANDBY_LOAD_FRACTION_OF_NOMINAL

        self.my_simulation_parameters: SimulationParameters = my_simulation_parameters
        self.config: ElectrolyzerControllerConfig = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        self.load_input: ComponentInput = self.add_input(
            self.component_name,
            ElectrolyzerController.ProvidedLoadInWatt,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            True,
        )

        self.standby_count_total: ComponentOutput = self.add_output(
            self.component_name,
            ElectrolyzerController.StandbyCount,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="standby count",
            aggregation=lt.OutputAggregation.LAST,
        )

        self.distributed_load: ComponentOutput = self.add_output(
            self.component_name,
            ElectrolyzerController.DistributedLoad,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KILOWATT,
            output_description="Load to electrolyzer",
        )

        self.current_mode_electrolyzer: ComponentOutput = self.add_output(
            self.component_name,
            ElectrolyzerController.CurrentMode,
            lt.LoadTypes.ACTIVATION,
            lt.Units.ANY,
            output_description="current mode of electrolyzer",
            aggregation=lt.OutputAggregation.NONE,
        )

        self.curtailed_load: ComponentOutput = self.add_output(
            self.component_name,
            ElectrolyzerController.CurtailedLoad,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KWH,
            output_description="The offered electricity outside the load band, summed up from the first step",
            aggregation=lt.OutputAggregation.LAST,
        )

        self.total_off_count: ComponentOutput = self.add_output(
            self.component_name,
            ElectrolyzerController.OffCount,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="Total count of switching off",
            aggregation=lt.OutputAggregation.LAST,
        )

    def initial_state(self) -> ElectrolyzerControllerState:
        """Return the state before the first step: the electrolyzer is off and every counter is zero."""
        return ElectrolyzerControllerState(machine_state=ElectrolyzerPhase.OFF)

    @staticmethod
    def evaluate_load(
        *,
        offered_load_in_kilowatt: float,
        min_load_in_kilowatt: float,
        max_load_in_kilowatt: float,
        standby_load_in_kilowatt: float,
    ) -> ElectrolyzerLoadEvaluation:
        """Return the requested operating regime, clipped load target in kW, and curtailed load in kW for one step.

        An offered load above ``max_load_in_kilowatt`` clips to ``max_load_in_kilowatt`` with regime ``ON`` and
        curtails the excess; a load in ``[min_load_in_kilowatt, max_load_in_kilowatt]`` is passed through with zero
        curtailment; a load in ``[standby_load_in_kilowatt, min_load_in_kilowatt)`` requests ``STANDBY`` and curtails
        the excess above ``standby_load_in_kilowatt``; a load strictly below ``standby_load_in_kilowatt`` requests
        ``OFF`` and curtails the entire offer. For example, 1700 kW offered against a 1000 kW maximum yields ``ON``,
        1000 kW target, and 700 kW curtailed.

        Args:
            offered_load_in_kilowatt: Non-negative electrical load offered to the electrolyzer, in kW.
            min_load_in_kilowatt: Minimum operating load of the electrolyzer, in kW.
            max_load_in_kilowatt: Maximum operating load of the electrolyzer, in kW.
            standby_load_in_kilowatt: Standby threshold load of the electrolyzer, in kW.

        Returns:
            An :class:`ElectrolyzerLoadEvaluation` carrying the requested mode, clipped target load in kW, and
            curtailed load in kW.

        Raises:
            ValueError: If ``offered_load_in_kilowatt`` or ``standby_load_in_kilowatt`` is negative, or the load band
                thresholds are out of order.
        """
        if offered_load_in_kilowatt < 0.0:
            raise ValueError(f"offered_load_in_kilowatt must be non-negative, got {offered_load_in_kilowatt} kW.")
        if standby_load_in_kilowatt < 0.0:
            raise ValueError(f"standby_load_in_kilowatt must be non-negative, got {standby_load_in_kilowatt} kW.")
        if min_load_in_kilowatt < standby_load_in_kilowatt:
            raise ValueError(
                f"min_load_in_kilowatt ({min_load_in_kilowatt} kW) must be >= "
                f"standby_load_in_kilowatt ({standby_load_in_kilowatt} kW)."
            )
        if max_load_in_kilowatt < min_load_in_kilowatt:
            raise ValueError(
                f"max_load_in_kilowatt ({max_load_in_kilowatt} kW) must be >= "
                f"min_load_in_kilowatt ({min_load_in_kilowatt} kW)."
            )

        if offered_load_in_kilowatt > max_load_in_kilowatt:
            return ElectrolyzerLoadEvaluation(
                target_mode=ElectrolyzerTargetMode.ON,
                target_load_in_kilowatt=max_load_in_kilowatt,
                curtailed_load_in_kilowatt=offered_load_in_kilowatt - max_load_in_kilowatt,
            )
        if offered_load_in_kilowatt >= min_load_in_kilowatt:
            return ElectrolyzerLoadEvaluation(
                target_mode=ElectrolyzerTargetMode.ON,
                target_load_in_kilowatt=offered_load_in_kilowatt,
                curtailed_load_in_kilowatt=0.0,
            )
        if offered_load_in_kilowatt >= standby_load_in_kilowatt:
            return ElectrolyzerLoadEvaluation(
                target_mode=ElectrolyzerTargetMode.STANDBY,
                target_load_in_kilowatt=standby_load_in_kilowatt,
                curtailed_load_in_kilowatt=offered_load_in_kilowatt - standby_load_in_kilowatt,
            )
        return ElectrolyzerLoadEvaluation(
            target_mode=ElectrolyzerTargetMode.OFF,
            target_load_in_kilowatt=0.0,
            curtailed_load_in_kilowatt=offered_load_in_kilowatt,
        )

    @staticmethod
    def next_state(
        *,
        previous_state: ElectrolyzerMachineState,
        target_mode: ElectrolyzerTargetMode,
        seconds_per_timestep: float,
        cold_start_time_to_min_in_seconds: float,
        warm_start_time_to_min_in_seconds: float,
    ) -> ElectrolyzerTransition:
        """Return the next electrolyzer state and cycle-counter increments from the previous state and requested mode.

        An off-side state (``OFF``, ``SWITCHING_OFF``, or ``StartingFromOff``) stays or returns to ``OFF`` on an
        ``OFF`` or ``STANDBY`` request because a cold electrolyzer cannot enter warm standby without starting up; an
        ``ON`` request from ``OFF`` or ``SWITCHING_OFF`` begins a cold start of
        ``cold_start_time_to_min_in_seconds`` seconds. Symmetrically, ``STANDBY`` and ``SWITCHING_STANDBY`` begin a
        warm start of ``warm_start_time_to_min_in_seconds`` seconds on ``ON``. An active start-up counts down by
        ``seconds_per_timestep`` per step until its remaining time is at most ``seconds_per_timestep``, at which point
        it advances to ``STARTING_TO_MIN`` and on the following ``ON`` step reaches ``ON``. Leaving ``ON`` for ``OFF``
        or ``STANDBY`` enters the corresponding switching phase and increments that cycle counter by ``1``.

        Args:
            previous_state: State at the start of the step.
            target_mode: Operating regime requested by the current offered load.
            seconds_per_timestep: Duration of the simulation timestep, in s.
            cold_start_time_to_min_in_seconds: Cold-start countdown duration to minimum load, in s.
            warm_start_time_to_min_in_seconds: Warm-start countdown duration to minimum load, in s.

        Returns:
            An :class:`ElectrolyzerTransition` with the next :data:`ElectrolyzerMachineState` and cycle-count
            increments.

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

        transition: ElectrolyzerTransition
        match previous_state:
            case ElectrolyzerPhase.OFF | ElectrolyzerPhase.SWITCHING_OFF:
                match target_mode:
                    case ElectrolyzerTargetMode.OFF | ElectrolyzerTargetMode.STANDBY:
                        transition = ElectrolyzerTransition(ElectrolyzerPhase.OFF)
                    case ElectrolyzerTargetMode.ON:
                        transition = ElectrolyzerTransition(StartingFromOff(cold_start_time_to_min_in_seconds))
                    case _:
                        assert_never(target_mode)
            case StartingFromOff(remaining_start_time_in_seconds=remaining):
                if remaining < 0.0:
                    raise ValueError(f"remaining_start_time_in_seconds must be non-negative, got {remaining} s.")
                match target_mode:
                    case ElectrolyzerTargetMode.OFF | ElectrolyzerTargetMode.STANDBY:
                        transition = ElectrolyzerTransition(ElectrolyzerPhase.OFF)
                    case ElectrolyzerTargetMode.ON:
                        next_cold_state: ElectrolyzerMachineState = (
                            ElectrolyzerPhase.STARTING_TO_MIN
                            if remaining <= seconds_per_timestep
                            else StartingFromOff(remaining - seconds_per_timestep)
                        )
                        transition = ElectrolyzerTransition(next_cold_state)
                    case _:
                        assert_never(target_mode)
            case ElectrolyzerPhase.STANDBY | ElectrolyzerPhase.SWITCHING_STANDBY:
                match target_mode:
                    case ElectrolyzerTargetMode.OFF:
                        transition = ElectrolyzerTransition(ElectrolyzerPhase.OFF)
                    case ElectrolyzerTargetMode.STANDBY:
                        transition = ElectrolyzerTransition(ElectrolyzerPhase.STANDBY)
                    case ElectrolyzerTargetMode.ON:
                        transition = ElectrolyzerTransition(StartingFromStandby(warm_start_time_to_min_in_seconds))
                    case _:
                        assert_never(target_mode)
            case StartingFromStandby(remaining_start_time_in_seconds=remaining):
                if remaining < 0.0:
                    raise ValueError(f"remaining_start_time_in_seconds must be non-negative, got {remaining} s.")
                match target_mode:
                    case ElectrolyzerTargetMode.OFF:
                        transition = ElectrolyzerTransition(ElectrolyzerPhase.OFF)
                    case ElectrolyzerTargetMode.STANDBY:
                        transition = ElectrolyzerTransition(ElectrolyzerPhase.STANDBY)
                    case ElectrolyzerTargetMode.ON:
                        next_warm_state: ElectrolyzerMachineState = (
                            ElectrolyzerPhase.STARTING_TO_MIN
                            if remaining <= seconds_per_timestep
                            else StartingFromStandby(remaining - seconds_per_timestep)
                        )
                        transition = ElectrolyzerTransition(next_warm_state)
                    case _:
                        assert_never(target_mode)
            case ElectrolyzerPhase.STARTING_TO_MIN:
                match target_mode:
                    case ElectrolyzerTargetMode.OFF:
                        transition = ElectrolyzerTransition(ElectrolyzerPhase.OFF)
                    case ElectrolyzerTargetMode.STANDBY:
                        transition = ElectrolyzerTransition(ElectrolyzerPhase.STANDBY)
                    case ElectrolyzerTargetMode.ON:
                        transition = ElectrolyzerTransition(ElectrolyzerPhase.ON)
                    case _:
                        assert_never(target_mode)
            case ElectrolyzerPhase.ON:
                match target_mode:
                    case ElectrolyzerTargetMode.OFF:
                        transition = ElectrolyzerTransition(ElectrolyzerPhase.SWITCHING_OFF, off_count_increment=1)
                    case ElectrolyzerTargetMode.STANDBY:
                        transition = ElectrolyzerTransition(
                            ElectrolyzerPhase.SWITCHING_STANDBY, standby_count_increment=1
                        )
                    case ElectrolyzerTargetMode.ON:
                        transition = ElectrolyzerTransition(ElectrolyzerPhase.ON)
                    case _:
                        assert_never(target_mode)
            case _:
                assert_never(previous_state)
        return transition

    @staticmethod
    def command_for_state(
        *,
        machine_state: ElectrolyzerMachineState,
        target_load_in_kilowatt: float,
        min_load_in_kilowatt: float,
        standby_power_in_kilowatt: float,
    ) -> ElectrolyzerCommand:
        """Return the distributed electrical load in kW and discrete mode signal for a controller machine state.

        Off-side states publish ``0.0`` kW and mode ``-1``; standby-side states publish ``standby_power_in_kilowatt``
        and mode ``0``; ``STARTING_TO_MIN`` publishes ``min_load_in_kilowatt`` and mode ``1``; ``ON`` publishes
        ``target_load_in_kilowatt`` and mode ``1``.

        Args:
            machine_state: The controller state after transitioning for the current step.
            target_load_in_kilowatt: Clipped offered load used when ``machine_state`` is ``ON``, in kW.
            min_load_in_kilowatt: Minimum operating load published during ``STARTING_TO_MIN``, in kW.
            standby_power_in_kilowatt: Standby power target published during standby-side states, in kW.

        Returns:
            An :class:`ElectrolyzerCommand` with ``distributed_load_in_kilowatt`` (kW) and ``mode_signal``
            (``-1``, ``0``, or ``1``).
        """
        match machine_state:
            case ElectrolyzerPhase.OFF | ElectrolyzerPhase.SWITCHING_OFF | StartingFromOff():
                return ElectrolyzerCommand(
                    distributed_load_in_kilowatt=0.0,
                    mode_signal=ElectrolyzerController.MODE_OFF,
                )
            case ElectrolyzerPhase.STANDBY | ElectrolyzerPhase.SWITCHING_STANDBY | StartingFromStandby():
                return ElectrolyzerCommand(
                    distributed_load_in_kilowatt=standby_power_in_kilowatt,
                    mode_signal=ElectrolyzerController.MODE_STANDBY,
                )
            case ElectrolyzerPhase.STARTING_TO_MIN:
                return ElectrolyzerCommand(
                    distributed_load_in_kilowatt=min_load_in_kilowatt,
                    mode_signal=ElectrolyzerController.MODE_ON,
                )
            case ElectrolyzerPhase.ON:
                return ElectrolyzerCommand(
                    distributed_load_in_kilowatt=target_load_in_kilowatt,
                    mode_signal=ElectrolyzerController.MODE_ON,
                )
            case _:
                assert_never(machine_state)

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""

    def decide(
        self, *, timestep: int, stsv: SingleTimeStepValues, state: ElectrolyzerControllerState
    ) -> ElectrolyzerControllerState:
        """Evaluate the offered electrical load and return the next machine state with the advanced counters.

        Args:
            timestep: The step; not used.
            stsv: The values of the pass, with the offered load in W.
            state: The state at the start of the step.

        Returns:
            The state of this pass.
        """
        evaluation = self.evaluate_load(
            offered_load_in_kilowatt=stsv.get_input_value(self.load_input) / self.WATTS_PER_KILOWATT,
            min_load_in_kilowatt=self.min_load,
            max_load_in_kilowatt=self.max_load,
            standby_load_in_kilowatt=self.standby_load,
        )
        transition = self.next_state(
            previous_state=state.machine_state,
            target_mode=evaluation.target_mode,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
            cold_start_time_to_min_in_seconds=self.cold_start_time_to_min_in_seconds,
            warm_start_time_to_min_in_seconds=self.warm_start_time_to_min_in_seconds,
        )
        return ElectrolyzerControllerState(
            machine_state=transition.machine_state,
            off_count=state.off_count + transition.off_count_increment,
            standby_count=state.standby_count + transition.standby_count_increment,
            curtailed_energy_in_kilowatt_hour=state.curtailed_energy_in_kilowatt_hour
            + evaluation.curtailed_load_in_kilowatt * self.my_simulation_parameters.seconds_per_timestep / self.SECONDS_PER_HOUR,
            target_load_in_kilowatt=evaluation.target_load_in_kilowatt,
        )

    def publish(self, *, stsv: SingleTimeStepValues, state: ElectrolyzerControllerState) -> None:
        """Write the command that follows from the state, and its counters."""
        command = self.command_for_state(
            machine_state=state.machine_state,
            target_load_in_kilowatt=state.target_load_in_kilowatt,
            min_load_in_kilowatt=self.min_load,
            standby_power_in_kilowatt=self.standby_power_in_kilowatt,
        )
        stsv.set_output_value(self.distributed_load, command.distributed_load_in_kilowatt)
        stsv.set_output_value(self.current_mode_electrolyzer, command.mode_signal)
        stsv.set_output_value(self.curtailed_load, state.curtailed_energy_in_kilowatt_hour)
        stsv.set_output_value(self.total_off_count, state.off_count)
        stsv.set_output_value(self.standby_count_total, state.standby_count)

    def write_to_report(self) -> list[str]:
        """Return report summary lines for the electrolyzer controller."""
        final_state = self.state_of_last_free_pass
        lines = list(self.controllerconfig.get_string_dict())
        lines.append(f"Component Name{self.component_name}")
        lines.append(f"Total curtailed load: {final_state.curtailed_energy_in_kilowatt_hour} [kWh]")
        lines.append(f"Number of times the system was switched off: {final_state.off_count} [#]")
        lines.append(f"Number of times the system was switched to standby mode: {final_state.standby_count} [#]")
        return lines
