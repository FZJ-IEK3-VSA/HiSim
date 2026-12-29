"""L2 controller that serves an electrical demand from a fuel cell and holds the cell in standby from a battery."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum, unique
from typing import ClassVar, NamedTuple, Union, assert_never

from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.component import ComponentInput, ComponentOutput, L2ControllerComponent, SingleTimeStepValues
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset
from hisim.contracts.cost_facts import CostRelevance
from hisim.explicit_state_controller import ExplicitStateController
from hisim.simulationparameters import SimulationParameters


@unique
class XtpOperationMode(str, Enum):
    """How the XtP fuel cell is driven by the L2 controller.

    Every member carries the operating-mode name as its value, so a serialized
    configuration keeps spelling the mode out exactly as the string-typed field
    did before -- the wire format is unchanged.

    STANDBY_LOAD: serve the demand, but never fall below the standby load, so
        the system is not switched off.
    STANDBY_AND_OFF_LOAD: like STANDBY_LOAD, but switch off once the standby
        load has been held for the standby operation time.
    """

    STANDBY_LOAD = "StandbyLoad"
    STANDBY_AND_OFF_LOAD = "StandbyandOffLoad"


@unique
class XtpDemandRegime(Enum):
    """Operating band into which the current electrical demand falls.

    Derived each step by comparing the non-negative electrical demand magnitude in kW
    against ``standby_load``.
    """

    #: Electrical demand lies strictly below ``standby_load``.
    BELOW_STANDBY = "BELOW_STANDBY"
    #: Electrical demand is at or above ``standby_load``.
    AT_OR_ABOVE_STANDBY = "AT_OR_ABOVE_STANDBY"


@unique
class XtpOperatingPhase(Enum):
    """Timerless operating phases of :class:`XTPController`.

    Together with :class:`XtpTimedStandby`, these three phases form the four-state tagged union
    :data:`XtpMachineState`. Only :class:`XtpTimedStandby` carries an elapsed-time counter, so a
    stale standby timer cannot exist outside timed standby in ``STANDBY_AND_OFF_LOAD`` mode.
    """

    #: Fuel cell serves the forwarded electrical demand with zero battery draw.
    RUNNING = "RUNNING"
    #: Fuel cell is held at ``standby_load`` indefinitely without a shutdown timeout.
    STANDBY = "STANDBY"
    #: Fuel cell is switched off (``0.0`` kW demand, ``0.0`` W from battery) after standby timeout.
    OFF = "OFF"


class XtpTimedStandby(NamedTuple):
    """Timed standby state tracking elapsed hold duration before shutdown.

    Entered only in :attr:`XtpOperationMode.STANDBY_AND_OFF_LOAD` while electrical demand lies
    strictly below ``standby_load``.
    """

    #: Time spent in standby since the demand fell below ``standby_load``, this step included, in s.
    elapsed_standby_time_in_seconds: float


#: Tagged-union state of the L2 XtP fuel-cell controller's state machine.
XtpMachineState = Union[XtpOperatingPhase, XtpTimedStandby]


class XtpCommand(NamedTuple):
    """Fuel-cell demand target and battery power flow published by :class:`XTPController`."""

    #: Electrical demand forwarded to the fuel cell system, in kW.
    demand_to_system_in_kilowatt: float
    #: Electrical power exchanged with the buffer battery (negative discharges to hold standby), in kW.
    power_from_battery_in_kilowatt: float


class XTPControllerState(NamedTuple):
    """Complete immutable state of :class:`XTPController` across timesteps.

    The published command is not part of it: it follows from the machine state and the demand
    (:meth:`XTPController.command_for_state`), so the two always agree. A ``NamedTuple`` is cheap to build in every
    pass.
    """

    #: Current operating state of the explicit state machine (phase or timed standby variant).
    machine_state: XtpMachineState
    #: The size of the electrical demand the step was decided on, in kW.
    demand_in_kilowatt: float = 0.0


@dataclass_json
@dataclass
class XTPControllerConfig(ConfigBase):
    """The standby output of an X-to-power fuel cell and the mode the L2 controller drives it in.

    The controller hands the whole demand to the fuel cell while it is at least ``standby_load``.
    Below that, :attr:`operation_mode` decides whether the cell is held at ``standby_load`` from the
    battery or is switched off after a while. The lowest and highest output of the cell are not its
    concern: they belong to the cell's own L1 controller, which keeps to them and publishes the
    demand it does not serve. :meth:`preset_standard` is a cell with 1 kW in standby::

        XTPControllerConfig.preset_standard("L2XTPController")
    """

    MAIN_CLASS = "hisim.components.controller_l2_xtp_fuel_cell_ems.XTPController"

    component_id: ComponentID
    #: Output the cell is held at while it is idle but not switched off, in kW.
    standby_load: float = 1.0
    #: Which of the two control laws of :class:`XtpOperationMode` the cell is driven by.
    operation_mode: XtpOperationMode = XtpOperationMode.STANDBY_LOAD
    #: How long the battery holds the cell in standby before it is switched off, in s; only
    #: :attr:`XtpOperationMode.STANDBY_AND_OFF_LOAD` reads it. An assumption: no data sheet or standard stands behind it.
    standby_operation_time_in_seconds: float = 7200.0

    def __post_init__(self) -> None:
        """Refuse a cell or a mode that cannot be, see :meth:`check`."""
        self.check()

    def check(self) -> None:
        """Turn the operation mode into its enum member and refuse values no cell can have.

        A configuration file spells the mode as a string, for example ``"StandbyLoad"``. :class:`XTPController` checks
        again when it is built, because a configuration can be changed after it was made.

        Raises:
            ValueError: If the mode is unknown, ``standby_load`` is not above 0, ``standby_operation_time_in_seconds``
                is negative, or one of the two is not finite.
        """
        try:
            self.operation_mode = XtpOperationMode(self.operation_mode)
        except ValueError:
            raise ValueError(
                f"Unknown XtP controller operation mode {self.operation_mode!r}. "
                f"Write one of {[mode.value for mode in XtpOperationMode]}."
            ) from None
        if not 0.0 < self.standby_load < math.inf:
            raise ValueError(f"{self.component_id.name}: standby_load must be above 0 kW and finite, got {self.standby_load} kW.")
        if not 0.0 <= self.standby_operation_time_in_seconds < math.inf:
            raise ValueError(
                f"{self.component_id.name}: standby_operation_time_in_seconds must be at least 0 s and finite, "
                f"got {self.standby_operation_time_in_seconds} s."
            )

    @preset(note="a cell held at 1 kW in standby")
    @classmethod
    def preset_standard(cls, name: str) -> "XTPControllerConfig":
        """The controller of a fuel cell with a standby output of 1 kW, which idles rather than switching off.

        The values are an assumption: no data sheet or standard stands behind them. For a real cell
        set the standby output of its data sheet.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            XTPControllerConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))


class XTPController(ExplicitStateController[XTPControllerState], L2ControllerComponent):
    """Serves an electrical demand from a fuel cell and holds the cell in standby from a battery.

    In each step :meth:`classify_demand` says whether the demand reaches the standby output, :meth:`next_state` what
    the cell then does, and :meth:`command_for_state` what the cell and the battery are asked for.

    The memory is the immutable :class:`XTPControllerState`; :class:`~hisim.explicit_state_controller.ExplicitStateController`
    saves and restores it and holds the decision in forced passes.

    In :attr:`XtpOperationMode.STANDBY_AND_OFF_LOAD` the cell is held in standby from the battery for
    ``standby_operation_time_in_seconds`` before it is switched off. The time is rounded up to whole steps: 7200 s are
    120 steps of 60 s or 8 steps of 900 s.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    #: Watts per kilowatt, converting the W demand input to kW and the kW battery output back to W.
    WATTS_PER_KILOWATT: ClassVar[float] = 1000.0

    # Inputs
    DemandLoad = "DemandLoad"

    # Outputs
    PowerFromThird = "PowerFromThird"
    DemandToSystem = "DemandToSystem"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: XTPControllerConfig,
        my_display_config: DisplayConfig | None = None,
    ) -> None:
        """Initialize the XtP L2 controller with its channels.

        Args:
            my_simulation_parameters: Simulation timing parameters, providing ``seconds_per_timestep``.
            config: Standby output and operating mode of the controlled fuel cell.
            my_display_config: Display metadata for post-processing; defaults to a fresh :class:`DisplayConfig`.

        Raises:
            ValueError: If the configuration was changed after it was made and is not possible any more.
        """
        config.check()
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.xtpcontrollerconfig = config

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

        self.demand_input: ComponentInput = self.add_input(
            self.component_name,
            XTPController.DemandLoad,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            True,
        )

        self.load_from_battery: ComponentOutput = self.add_output(
            self.component_name,
            XTPController.PowerFromThird,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            output_description="Discharges the battery in case of no power production",
        )

        self.demand_to_system: ComponentOutput = self.add_output(
            self.component_name,
            XTPController.DemandToSystem,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KILOWATT,
            output_description="distributes demand to the system",
        )

    def initial_state(self) -> XTPControllerState:
        """Return the state before the first step: standby.

        Starts in timerless :attr:`XtpOperatingPhase.STANDBY` (zero elapsed timed-standby duration) so
        that ``STANDBY_AND_OFF_LOAD`` holds standby for the full ``standby_operation_time_in_seconds``
        before switching off if step 0 starts below ``standby_load``.
        """
        return XTPControllerState(machine_state=XtpOperatingPhase.STANDBY)

    @staticmethod
    def classify_demand(
        *,
        demand_in_kilowatt: float,
        standby_load_in_kilowatt: float,
    ) -> XtpDemandRegime:
        """Return whether the electrical demand magnitude in kW meets or falls below the standby threshold.

        A demand at or above ``standby_load_in_kilowatt`` returns ``AT_OR_ABOVE_STANDBY``; a demand
        strictly below ``standby_load_in_kilowatt`` returns ``BELOW_STANDBY``.

        Args:
            demand_in_kilowatt: Non-negative electrical demand magnitude for the step, in kW.
            standby_load_in_kilowatt: Standby output threshold of the fuel cell, in kW.

        Returns:
            The classified :class:`XtpDemandRegime`.
        """
        if demand_in_kilowatt >= standby_load_in_kilowatt:
            return XtpDemandRegime.AT_OR_ABOVE_STANDBY
        return XtpDemandRegime.BELOW_STANDBY

    @staticmethod
    def next_state(
        *,
        previous_state: XtpMachineState,
        operation_mode: XtpOperationMode,
        demand_regime: XtpDemandRegime,
        seconds_per_timestep: float,
        max_standby_time_in_seconds: float,
    ) -> XtpMachineState:
        """Return what the fuel cell does in a step, from what it did in the step before and the demand.

        For example, with steps of 900 s and a longest standby of 7200 s, a running cell whose demand falls below the
        standby output is ``XtpTimedStandby(900.0)`` in the first step, ``XtpTimedStandby(7200.0)`` in the eighth and
        ``OFF`` in the ninth. With a longest standby of 0 s it is ``OFF`` in the first.

        Args:
            previous_state: What the cell did in the step before.
            operation_mode: The configured control law.
            demand_regime: Whether the demand reaches the standby output.
            seconds_per_timestep: The step length, in s.
            max_standby_time_in_seconds: How long the battery holds the cell in standby, in s.

        Returns:
            The state of the step.
        """
        if demand_regime is XtpDemandRegime.AT_OR_ABOVE_STANDBY:
            return XtpOperatingPhase.RUNNING
        if operation_mode is XtpOperationMode.STANDBY_LOAD:
            return XtpOperatingPhase.STANDBY
        if previous_state is XtpOperatingPhase.OFF:
            return XtpOperatingPhase.OFF
        elapsed_in_seconds = previous_state.elapsed_standby_time_in_seconds if isinstance(previous_state, XtpTimedStandby) else 0.0
        if elapsed_in_seconds >= max_standby_time_in_seconds:
            return XtpOperatingPhase.OFF
        return XtpTimedStandby(elapsed_in_seconds + seconds_per_timestep)

    @staticmethod
    def command_for_state(
        *,
        machine_state: XtpMachineState,
        demand_in_kilowatt: float,
        standby_load_in_kilowatt: float,
    ) -> XtpCommand:
        """Return the fuel-cell demand and buffer-battery power targets in kW for an XtP machine state.

        ``RUNNING`` forwards ``demand_in_kilowatt`` with ``0.0`` kW battery draw; ``STANDBY`` and
        :class:`XtpTimedStandby` hold the fuel cell at ``standby_load_in_kilowatt`` with
        ``-standby_load_in_kilowatt`` from the battery; ``OFF`` publishes ``0.0`` kW on both channels.

        Args:
            machine_state: Controller state after transitioning for the current step.
            demand_in_kilowatt: Non-negative electrical demand magnitude used when ``RUNNING``, in kW.
            standby_load_in_kilowatt: Standby output target used during standby states, in kW.

        Returns:
            An :class:`XtpCommand` with ``demand_to_system_in_kilowatt`` and
            ``power_from_battery_in_kilowatt``, both in kW.
        """
        match machine_state:
            case XtpOperatingPhase.RUNNING:
                return XtpCommand(
                    demand_to_system_in_kilowatt=demand_in_kilowatt,
                    power_from_battery_in_kilowatt=0.0,
                )
            case XtpOperatingPhase.STANDBY | XtpTimedStandby():
                return XtpCommand(
                    demand_to_system_in_kilowatt=standby_load_in_kilowatt,
                    power_from_battery_in_kilowatt=-standby_load_in_kilowatt,
                )
            case XtpOperatingPhase.OFF:
                return XtpCommand(
                    demand_to_system_in_kilowatt=0.0,
                    power_from_battery_in_kilowatt=0.0,
                )
            case _:
                assert_never(machine_state)

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""

    def decide(self, *, timestep: int, stsv: SingleTimeStepValues, state: XTPControllerState) -> XTPControllerState:
        """Evaluate the electrical demand and return the next machine state.

        Args:
            timestep: The step; not used.
            stsv: The values of the pass, with the demand in W.
            state: The state at the start of the step.

        Returns:
            The state of this pass.
        """
        demand_in_kilowatt = abs(stsv.get_input_value(self.demand_input) / self.WATTS_PER_KILOWATT)
        demand_regime = self.classify_demand(
            demand_in_kilowatt=demand_in_kilowatt,
            standby_load_in_kilowatt=self.standby_load,
        )
        next_machine_state = self.next_state(
            previous_state=state.machine_state,
            operation_mode=self.operation_mode,
            demand_regime=demand_regime,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
            max_standby_time_in_seconds=self.standby_operation_time_in_seconds,
        )
        return XTPControllerState(machine_state=next_machine_state, demand_in_kilowatt=demand_in_kilowatt)

    def publish(self, *, stsv: SingleTimeStepValues, state: XTPControllerState) -> None:
        """Write the fuel-cell demand in kW and the battery power in W that follow from the state."""
        command = self.command_for_state(
            machine_state=state.machine_state,
            demand_in_kilowatt=state.demand_in_kilowatt,
            standby_load_in_kilowatt=self.standby_load,
        )
        stsv.set_output_value(self.load_from_battery, command.power_from_battery_in_kilowatt * self.WATTS_PER_KILOWATT)
        stsv.set_output_value(self.demand_to_system, command.demand_to_system_in_kilowatt)

    def write_to_report(self) -> list[str]:
        """Return configuration report lines for the XtP controller."""
        return self.xtpcontrollerconfig.get_string_dict()
