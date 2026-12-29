"""L2 controller that splits renewable power between a power-to-X plant and a battery."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum, unique
from typing import Any, ClassVar, NamedTuple, Union, assert_never

from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.component import ComponentInput, ComponentOutput, L2ControllerComponent, SingleTimeStepValues
from hisim.components.generic_electrolyzer_h2 import check_electrolyzer_load_band, read_electrolyzer_variant
from hisim.config import ComponentID, ConfigBase, DisplayConfig, constructor
from hisim.contracts.cost_facts import CostRelevance
from hisim.explicit_state_controller import ExplicitStateController
from hisim.simulationparameters import SimulationParameters


@unique
class PtxOperationMode(str, Enum):
    """How the PtX system is driven by the L2 controller.

    Every member carries the operating-mode name as its value, so a serialized
    configuration keeps spelling the mode out exactly as the string-typed field
    did before -- the wire format is unchanged.

    The four modes:

    - ``NOMINAL_LOAD``: run at the constant nominal load.
    - ``MINIMUM_LOAD``: follow the load within the part-load range.
    - ``STANDBY_LOAD``: follow the load, but never fall below the standby load, so the system
      is not switched off.
    - ``STANDBY_AND_OFF_LOAD``: like ``STANDBY_LOAD``, but switch off once the standby load has
      been held for the standby operation time.
    """

    NOMINAL_LOAD = "NominalLoad"
    MINIMUM_LOAD = "MinimumLoad"
    STANDBY_LOAD = "StandbyLoad"
    STANDBY_AND_OFF_LOAD = "StandbyandOffLoad"


@unique
class PtxLoadRegime(Enum):
    """Operating band into which the current renewable electrical load falls.

    Derived each step from the offered renewable load and the configured load thresholds
    ``[standby_load, min_load]``.
    """

    #: Offered renewable load lies strictly below ``standby_load``, so standby needs the battery.
    BELOW_STANDBY = "BELOW_STANDBY"
    #: Offered renewable load lies in ``[standby_load, min_load)`` (covers standby without draining the battery).
    STANDBY_BAND = "STANDBY_BAND"
    #: Offered renewable load is at or above ``min_load``.
    ACTIVE_BAND = "ACTIVE_BAND"


@unique
class PtxOperatingPhase(Enum):
    """Timerless operating phases of :class:`PTXController`.

    Together with :class:`PtxTimedStandby`, these three phases form the four-state tagged union
    :data:`PtxMachineState`. Only :class:`PtxTimedStandby` carries an elapsed-time counter, so a stale
    standby timer cannot exist outside battery-backed standby in ``STANDBY_AND_OFF_LOAD`` mode.
    """

    #: Plant runs at active load (nominal load or clamped part-load).
    RUNNING = "RUNNING"
    #: Plant is held at ``standby_load`` without an active shutdown timeout.
    STANDBY = "STANDBY"
    #: Plant is switched off (``0.0`` kW to plant and ``0.0`` kW to battery) after standby timeout.
    OFF = "OFF"


class PtxTimedStandby(NamedTuple):
    """Battery-backed standby state tracking elapsed hold duration before shutdown.

    Entered only in :attr:`PtxOperationMode.STANDBY_AND_OFF_LOAD` while offered renewable load lies
    strictly below ``standby_load``.
    """

    #: Time spent in battery-backed standby since the offer fell below ``standby_load``, this step included, in s.
    elapsed_standby_time_in_seconds: float


#: Tagged-union state of the L2 PtX controller's state machine.
PtxMachineState = Union[PtxOperatingPhase, PtxTimedStandby]


class PtxLoadEvaluation(NamedTuple):
    """Result of classifying one step's offered renewable load against the plant's load band."""

    #: Load regime used by :meth:`PTXController.next_state`.
    load_regime: PtxLoadRegime
    #: Electrical load sent to the plant when the resulting state is :attr:`PtxOperatingPhase.RUNNING`, in kW.
    running_load_in_kilowatt: float


class PtxCommand(NamedTuple):
    """Power split between the PtX plant and the buffer battery published by :class:`PTXController`."""

    #: Electrical power directed to the PtX plant, in kW.
    load_to_system_in_kilowatt: float
    #: Electrical power directed to the buffer battery (positive charges, negative discharges), in kW.
    power_to_battery_in_kilowatt: float


class PTXControllerState(NamedTuple):
    """Complete immutable state of :class:`PTXController` across timesteps.

    The published power split is not part of it: it follows from the machine state and the offered load
    (:meth:`PTXController.command_for_state`), so the two always agree. A ``NamedTuple`` is cheap to build in every
    pass.
    """

    #: Current operating state of the explicit state machine (phase or timed standby variant).
    machine_state: PtxMachineState
    #: Cumulative electrical energy exchanged with the buffer battery across timesteps, in kWh.
    total_energy_to_battery_in_kwh: float = 0.0
    #: The renewable load the step was decided on, in kW.
    res_load_in_kilowatt: float = 0.0


@dataclass_json
@dataclass
class PTXControllerConfig(ConfigBase):
    """Load band of a power-to-X plant and the mode the L2 controller drives it in.

    The controller splits the renewable power it is offered between the plant and a buffer
    battery, and :attr:`operation_mode` is how it does that; the four loads say what the plant
    can take. All four come out of one row of the electrolyzer manufacturer table, so the only
    builder is :meth:`for_device`::

        PTXControllerConfig.for_device(
            "L2PtXController", "HTecME450", PtxOperationMode.NOMINAL_LOAD
        )

    There is no preset: every number belongs to a device the table names, so there is no
    default plant to state.
    """

    MAIN_CLASS = "hisim.components.controller_l2_ptx_energy_management_system.PTXController"

    component_id: ComponentID
    #: Nominal electrical load of the plant, in kW.
    nom_load: float
    #: Lowest load the plant may be run at, in kW.
    min_load: float
    #: Highest load the controller hands over, in kW.
    max_load: float
    #: Load the plant is held at while it is idle but not switched off, in kW.
    standby_load: float
    #: Which of the four control laws of :class:`PtxOperationMode` the plant is driven by.
    operation_mode: PtxOperationMode
    #: How long the battery holds the plant in standby before it is switched off, in s; only
    #: :attr:`PtxOperationMode.STANDBY_AND_OFF_LOAD` reads it. An assumption: no data sheet or standard stands behind it.
    standby_operation_time_in_seconds: float = 3600.0

    def __post_init__(self) -> None:
        """Refuse a plant or a mode that cannot be, see :meth:`check`."""
        self.check()

    def check(self) -> None:
        """Turn the operation mode into its enum member and refuse values no plant can have.

        A configuration file spells the mode as a string, for example ``"StandbyLoad"``. :class:`PTXController` checks
        again when it is built, because a configuration can be changed after it was made.

        Raises:
            ValueError: If the mode is unknown, unless ``0 < standby_load <= min_load <= nom_load <= max_load``, or if
                ``standby_operation_time_in_seconds`` is negative; every value has to be stated and finite.
        """
        try:
            self.operation_mode = PtxOperationMode(self.operation_mode)
        except ValueError:
            raise ValueError(
                f"Unknown PtX controller operation mode {self.operation_mode!r}. "
                f"Write one of {[mode.value for mode in PtxOperationMode]}."
            ) from None
        check_electrolyzer_load_band(
            name=self.component_id.name,
            standby_load_in_kilowatt=self.standby_load,
            min_load_in_kilowatt=self.min_load,
            nom_load_in_kilowatt=self.nom_load,
            max_load_in_kilowatt=self.max_load,
        )
        if not 0.0 <= self.standby_operation_time_in_seconds < math.inf:
            raise ValueError(
                f"{self.component_id.name}: standby_operation_time_in_seconds must be at least 0 s and finite, "
                f"got {self.standby_operation_time_in_seconds} s."
            )

    #: the manufacturer-table fields this controller is built from, checked before any is read.
    TABLE_FIELDS: ClassVar[tuple[str, ...]] = ("nom_load", "min_load", "max_load", "standby_load")

    @staticmethod
    def read_config(electrolyzer_name: str) -> dict[str, Any]:
        """Returns the manufacturer table's row for that device, refusing a name it does not carry.

        The lookup is the electrolyzer module's own, so this controller, the L1 controller and the
        machine itself accept and refuse exactly the same device names. It used to answer an
        unknown name with an empty dictionary, out of which the zero fallbacks below built a PtX
        system whose four loads were all zero -- a mistyped name ran, and ran nothing.

        Args:
            electrolyzer_name: the device name as written by the setup or the configuration file.

        Returns:
            The row of "Electrolyzer variants" belonging to that device, carrying every field in
            :attr:`TABLE_FIELDS`.

        Raises:
            ValueError: if no device of that name is in the table, or its row lacks one of the
                fields this controller reads.
        """
        return read_electrolyzer_variant(electrolyzer_name, required_fields=PTXControllerConfig.TABLE_FIELDS)

    @constructor(note="one device of the manufacturer table, driven in one operating mode")
    @classmethod
    def for_device(
        cls,
        name: str,
        electrolyzer_name: str,
        operation_mode: PtxOperationMode,
    ) -> "PTXControllerConfig":
        """Builds the PtX controller of the plant one row of the manufacturer table describes.

        The mode selects how the plant is driven; see :class:`PtxOperationMode` for what each
        member means::

            PTXControllerConfig.for_device(
                "L2PtXController", "HTecME450", PtxOperationMode.NOMINAL_LOAD
            )

        The four loads are read straight out of the row, which :meth:`read_config` has already
        checked carries all of them: a table entry missing one is an error naming the field and
        the device, not a load of zero.

        Args:
            name: Instance name of the controller; its ``ComponentID`` is built from it.
            electrolyzer_name: The device name as the manufacturer table spells it, e.g.
                ``"HTecME450"``.
            operation_mode: How the PtX system is to be driven.

        Returns:
            A fresh configuration of that device's PtX controller; nothing about it is shared
            with any other instance.

        Raises:
            ValueError: If no device of that name is in the table, its row lacks one of the four
                loads this controller reads, or the row's loads are not a band, for example because
                its standby load is not known.
        """
        row = cls.read_config(electrolyzer_name)
        return cls(
            component_id=ComponentID(name=name),
            nom_load=row["nom_load"],
            min_load=row["min_load"],
            max_load=row["max_load"],
            standby_load=row["standby_load"],
            operation_mode=operation_mode,
        )


class PTXController(ExplicitStateController[PTXControllerState], L2ControllerComponent):
    """Splits renewable power between a power-to-X plant and a battery.

    In each step :meth:`evaluate_load` says which band the offered load falls into, :meth:`next_state` what the plant
    then does, and :meth:`command_for_state` how the power is split. The battery takes what the plant leaves and covers
    what it lacks.

    The memory is the immutable :class:`PTXControllerState`; :class:`~hisim.explicit_state_controller.ExplicitStateController`
    saves and restores it and holds the decision in forced passes.

    In :attr:`PtxOperationMode.STANDBY_AND_OFF_LOAD` the plant is held in standby from the battery for
    ``standby_operation_time_in_seconds`` before it is switched off. The time is rounded up to whole steps: 3600 s are
    60 steps of 60 s or 4 steps of 900 s.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    #: Seconds per hour, used to integrate battery power in kW into cumulative energy in kWh.
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0

    # Inputs
    RESLoad = "RESLoad"

    # Outputs
    PowerToBattery = "PowerToBattery"
    PowerToSystem = "PowerToSystem"
    EnergyToBattery = "EnergyToBattery"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: PTXControllerConfig,
        my_display_config: DisplayConfig | None = None,
    ) -> None:
        """Initialize the PtX L2 controller with its load band and channels.

        Args:
            my_simulation_parameters: Simulation timing parameters, providing ``seconds_per_timestep``.
            config: Load-band and operating-mode configuration for the controlled PtX plant.
            my_display_config: Display metadata for post-processing; defaults to a fresh :class:`DisplayConfig`.

        Raises:
            ValueError: If the configuration was changed after it was made and is not possible any more.
        """
        config.check()
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.ptx_controller_config = config

        self.nom_load = config.nom_load
        self.min_load = config.min_load
        self.max_load = config.max_load
        self.standby_load = config.standby_load
        self.operation_mode = config.operation_mode
        self.standby_operation_time_in_seconds = config.standby_operation_time_in_seconds

        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        self.load_input: ComponentInput = self.add_input(
            self.component_name,
            PTXController.RESLoad,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KILOWATT,
            True,
        )

        self.load_to_battery: ComponentOutput = self.add_output(
            self.component_name,
            PTXController.PowerToBattery,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KILOWATT,
            output_description="Charges or discharges the battery",
        )
        self.energy_to_battery: ComponentOutput = self.add_output(
            self.component_name,
            PTXController.EnergyToBattery,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KWH,
            output_description="Charges or discharges the battery",
            aggregation=lt.OutputAggregation.LAST,
        )

        self.load_to_system: ComponentOutput = self.add_output(
            self.component_name,
            PTXController.PowerToSystem,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KILOWATT,
            output_description="distributes RES load to the system",
        )

    def initial_state(self) -> PTXControllerState:
        """Return the state before the first step: standby, with no energy exchanged with the battery.

        Starts in timerless :attr:`PtxOperatingPhase.STANDBY` (zero elapsed battery-backed standby time)
        so that ``STANDBY_AND_OFF_LOAD`` holds standby for the full ``standby_operation_time_in_seconds``
        before switching off if step 0 starts below ``standby_load``.
        """
        return PTXControllerState(machine_state=PtxOperatingPhase.STANDBY)

    @staticmethod
    def evaluate_load(
        *,
        operation_mode: PtxOperationMode,
        res_load_in_kilowatt: float,
        nom_load_in_kilowatt: float,
        min_load_in_kilowatt: float,
        max_load_in_kilowatt: float,
        standby_load_in_kilowatt: float,
    ) -> PtxLoadEvaluation:
        """Return the load regime and active running load in kW for one step's offered renewable power.

        Classifies ``res_load_in_kilowatt`` into ``ACTIVE_BAND`` (``>= min_load_in_kilowatt``),
        ``STANDBY_BAND`` (``[standby_load_in_kilowatt, min_load_in_kilowatt)``), or ``BELOW_STANDBY``
        (``< standby_load_in_kilowatt``). In ``NOMINAL_LOAD`` the active running load is always
        ``nom_load_in_kilowatt``; in every other mode it is ``res_load_in_kilowatt`` clamped to
        ``[min_load_in_kilowatt, max_load_in_kilowatt]``.

        Args:
            operation_mode: Configured L2 operating law.
            res_load_in_kilowatt: Offered renewable electrical power for the step, in kW.
            nom_load_in_kilowatt: Nominal electrical load of the plant, in kW.
            min_load_in_kilowatt: Minimum active load of the plant, in kW.
            max_load_in_kilowatt: Maximum active load of the plant, in kW.
            standby_load_in_kilowatt: Standby load threshold of the plant, in kW.

        Returns:
            A :class:`PtxLoadEvaluation` carrying the classified :class:`PtxLoadRegime` and active
            running load target in kW.

        Raises:
            ValueError: If the offered power is negative or not a number: a source offers power, it never draws it here.
        """
        if not res_load_in_kilowatt >= 0.0:
            raise ValueError(f"The renewable power offered to the PtX plant must be at least 0 kW, got {res_load_in_kilowatt} kW.")
        if res_load_in_kilowatt >= min_load_in_kilowatt:
            load_regime = PtxLoadRegime.ACTIVE_BAND
        elif res_load_in_kilowatt >= standby_load_in_kilowatt:
            load_regime = PtxLoadRegime.STANDBY_BAND
        else:
            load_regime = PtxLoadRegime.BELOW_STANDBY

        match operation_mode:
            case PtxOperationMode.NOMINAL_LOAD:
                running_load_in_kilowatt = nom_load_in_kilowatt
            case (
                PtxOperationMode.MINIMUM_LOAD
                | PtxOperationMode.STANDBY_LOAD
                | PtxOperationMode.STANDBY_AND_OFF_LOAD
            ):
                running_load_in_kilowatt = min(max(res_load_in_kilowatt, min_load_in_kilowatt), max_load_in_kilowatt)
            case _:
                assert_never(operation_mode)

        return PtxLoadEvaluation(
            load_regime=load_regime,
            running_load_in_kilowatt=running_load_in_kilowatt,
        )

    @staticmethod
    def next_state(
        *,
        previous_state: PtxMachineState,
        operation_mode: PtxOperationMode,
        load_regime: PtxLoadRegime,
        seconds_per_timestep: float,
        max_standby_time_in_seconds: float,
    ) -> PtxMachineState:
        """Return what the plant does in a step, from what it did in the step before and the offered load.

        For example, with steps of 900 s and a longest standby of 3600 s, a running plant whose offer falls below the
        standby load is ``PtxTimedStandby(900.0)`` in the first step, ``PtxTimedStandby(3600.0)`` in the fourth and
        ``OFF`` in the fifth. With a longest standby of 0 s it is ``OFF`` in the first.

        Args:
            previous_state: What the plant did in the step before.
            operation_mode: The configured control law.
            load_regime: The band the offered load falls into.
            seconds_per_timestep: The step length, in s.
            max_standby_time_in_seconds: How long the battery holds the plant in standby, in s.

        Returns:
            The state of the step.
        """
        if operation_mode in (PtxOperationMode.NOMINAL_LOAD, PtxOperationMode.MINIMUM_LOAD) or load_regime is PtxLoadRegime.ACTIVE_BAND:
            return PtxOperatingPhase.RUNNING
        if operation_mode is PtxOperationMode.STANDBY_LOAD or load_regime is PtxLoadRegime.STANDBY_BAND:
            return PtxOperatingPhase.STANDBY
        if previous_state is PtxOperatingPhase.OFF:
            return PtxOperatingPhase.OFF
        elapsed_in_seconds = previous_state.elapsed_standby_time_in_seconds if isinstance(previous_state, PtxTimedStandby) else 0.0
        if elapsed_in_seconds >= max_standby_time_in_seconds:
            return PtxOperatingPhase.OFF
        return PtxTimedStandby(elapsed_in_seconds + seconds_per_timestep)

    @staticmethod
    def command_for_state(
        *,
        machine_state: PtxMachineState,
        res_load_in_kilowatt: float,
        running_load_in_kilowatt: float,
        standby_load_in_kilowatt: float,
    ) -> PtxCommand:
        """Return the plant and buffer-battery power targets in kW for a PtX machine state.

        ``RUNNING`` sends ``running_load_in_kilowatt`` to the plant and the surplus or deficit
        ``res_load_in_kilowatt - running_load_in_kilowatt`` to the battery; ``STANDBY`` and
        :class:`PtxTimedStandby` hold the plant at ``standby_load_in_kilowatt`` with the difference
        routed to or from the battery; ``OFF`` sends ``0.0`` kW to both plant and battery.

        Args:
            machine_state: Controller state after transitioning for the current step.
            res_load_in_kilowatt: Offered renewable electrical power for the step, in kW.
            running_load_in_kilowatt: Active load target used when ``machine_state`` is ``RUNNING``, in kW.
            standby_load_in_kilowatt: Standby load target used during standby states, in kW.

        Returns:
            A :class:`PtxCommand` with ``load_to_system_in_kilowatt`` and ``power_to_battery_in_kilowatt``,
            both in kW.
        """
        match machine_state:
            case PtxOperatingPhase.RUNNING:
                return PtxCommand(
                    load_to_system_in_kilowatt=running_load_in_kilowatt,
                    power_to_battery_in_kilowatt=res_load_in_kilowatt - running_load_in_kilowatt,
                )
            case PtxOperatingPhase.STANDBY | PtxTimedStandby():
                return PtxCommand(
                    load_to_system_in_kilowatt=standby_load_in_kilowatt,
                    power_to_battery_in_kilowatt=res_load_in_kilowatt - standby_load_in_kilowatt,
                )
            case PtxOperatingPhase.OFF:
                return PtxCommand(
                    load_to_system_in_kilowatt=0.0,
                    power_to_battery_in_kilowatt=0.0,
                )
            case _:
                assert_never(machine_state)

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""

    def evaluate_offer(self, res_load_in_kilowatt: float) -> PtxLoadEvaluation:
        """Return :meth:`evaluate_load` of an offered renewable load, in kW, for the configured mode and load band."""
        return self.evaluate_load(
            operation_mode=self.operation_mode,
            res_load_in_kilowatt=res_load_in_kilowatt,
            nom_load_in_kilowatt=self.nom_load,
            min_load_in_kilowatt=self.min_load,
            max_load_in_kilowatt=self.max_load,
            standby_load_in_kilowatt=self.standby_load,
        )

    def decide(self, *, timestep: int, stsv: SingleTimeStepValues, state: PTXControllerState) -> PTXControllerState:
        """Evaluate the offered renewable load and return the next machine state with the battery energy.

        Args:
            timestep: The step; not used.
            stsv: The values of the pass, with the offered load in kW.
            state: The state at the start of the step.

        Returns:
            The state of this pass.
        """
        res_load_in_kilowatt = stsv.get_input_value(self.load_input)
        evaluation = self.evaluate_offer(res_load_in_kilowatt)
        next_machine_state = self.next_state(
            previous_state=state.machine_state,
            operation_mode=self.operation_mode,
            load_regime=evaluation.load_regime,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
            max_standby_time_in_seconds=self.standby_operation_time_in_seconds,
        )
        command = self.command_for_state(
            machine_state=next_machine_state,
            res_load_in_kilowatt=res_load_in_kilowatt,
            running_load_in_kilowatt=evaluation.running_load_in_kilowatt,
            standby_load_in_kilowatt=self.standby_load,
        )
        energy_delta_in_kwh = command.power_to_battery_in_kilowatt * (
            self.my_simulation_parameters.seconds_per_timestep / self.SECONDS_PER_HOUR
        )
        return PTXControllerState(
            machine_state=next_machine_state,
            total_energy_to_battery_in_kwh=state.total_energy_to_battery_in_kwh + energy_delta_in_kwh,
            res_load_in_kilowatt=res_load_in_kilowatt,
        )

    def publish(self, *, stsv: SingleTimeStepValues, state: PTXControllerState) -> None:
        """Write the power split that follows from the state, and its battery energy."""
        command = self.command_for_state(
            machine_state=state.machine_state,
            res_load_in_kilowatt=state.res_load_in_kilowatt,
            running_load_in_kilowatt=self.evaluate_offer(state.res_load_in_kilowatt).running_load_in_kilowatt,
            standby_load_in_kilowatt=self.standby_load,
        )
        stsv.set_output_value(self.load_to_battery, command.power_to_battery_in_kilowatt)
        stsv.set_output_value(self.load_to_system, command.load_to_system_in_kilowatt)
        stsv.set_output_value(self.energy_to_battery, state.total_energy_to_battery_in_kwh)

    def write_to_report(self) -> list[str]:
        """Return configuration report lines for the PtX controller."""
        return self.ptx_controller_config.get_string_dict()
