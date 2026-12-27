"""L2 XtP fuel-cell energy management controller and explicit state machine."""

from __future__ import annotations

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
    strictly below ``standby_load``. Built as a ``NamedTuple`` rather than a frozen dataclass to
    keep per-pass ``i_simulate`` allocations small.
    """

    #: Cumulative time spent in timed standby during the current low-demand spell, in s (non-negative).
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

    It also carries the command decided for the step, so a forced pass publishes the decision of the last unforced
    pass. A ``NamedTuple`` is cheap to build in every pass.
    """

    #: Current operating state of the explicit state machine (phase or timed standby variant).
    machine_state: XtpMachineState
    #: Fuel-cell demand and battery power decided for the step.
    command: XtpCommand


@dataclass_json
@dataclass
class XTPControllerConfig(ConfigBase):
    """Output band of an X-to-power fuel cell and the mode the L2 controller drives it in.

    The controller serves the electricity demand from the fuel cell as far as the band
    ``min_output`` … ``max_output`` allows, takes the rest from a battery, and
    :attr:`operation_mode` decides whether the cell is held at ``standby_load`` or switched
    off once the demand is gone. :meth:`preset_standard` is the 10 kW cell::

        XTPControllerConfig.preset_standard("L2XTPController")
    """

    MAIN_CLASS = "hisim.components.controller_l2_xtp_fuel_cell_ems.XTPController"

    component_id: ComponentID
    #: Nominal electrical output of the fuel cell, in kW.
    nom_output: float = 10.0
    #: Lowest output the cell may be run at, in kW; below it the controller goes to standby.
    min_output: float = 2.0
    #: Highest output the controller asks for, in kW.
    max_output: float = 10.0
    #: Output the cell is held at while it is idle but not switched off, in kW.
    standby_load: float = 1.0
    #: Which of the two control laws of :class:`XtpOperationMode` the cell is driven by.
    operation_mode: XtpOperationMode = XtpOperationMode.STANDBY_LOAD

    def __post_init__(self) -> None:
        """Normalise the operation mode and validate that the output band is ordered and non-negative.

        The mode is wire format: a configuration read from JSON, from HDF5 or written by
        hand arrives carrying the plain string the field has always been serialized as,
        while a caller in Python passes the member. Both are accepted here and both leave
        as the member, so only one kind of value ever reaches the control law.

        Raises:
            ValueError: If ``operation_mode`` is unknown, ``nom_output`` is not positive,
                any output is negative, or ``standby_load <= min_output <= max_output`` does not hold.
        """
        try:
            self.operation_mode = XtpOperationMode(self.operation_mode)
        except ValueError:
            raise ValueError(
                f"Unknown XtP controller operation mode {self.operation_mode!r}. "
                f"Write one of {[mode.value for mode in XtpOperationMode]}."
            ) from None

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

    @preset(note="a 10 kW cell between 2 and 10 kW, held at standby")
    @classmethod
    def preset_standard(cls, name: str) -> "XTPControllerConfig":
        """The controller of a 10 kW fuel cell running between 2 and 10 kW.

        The field defaults are that band with a 1 kW standby output, driven in
        :attr:`XtpOperationMode.STANDBY_LOAD`, so the cell idles rather than switching off.
        Those are the only figures anyone runs this controller at: its one former builder read
        a manufacturer table that is not in this repository, so the class had no default at all
        and the values here are the ones its tests state. ``standard`` is the name, since the
        band names no device and no manufacturer.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            XTPControllerConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))


class XTPController(ExplicitStateController[XTPControllerState], L2ControllerComponent):
    """L2 state-machine controller that dispatches electrical demand between a fuel cell and a buffer battery.

    State-machine pattern: :meth:`classify_demand` maps the electrical demand magnitude in kW to an
    :class:`XtpDemandRegime`; :meth:`next_state` advances :data:`XtpMachineState` via exhaustive
    ``match`` / ``assert_never``; :meth:`command_for_state` maps the resulting state to the system
    demand and battery power targets. The memory is the immutable :class:`XTPControllerState`;
    :class:`~hisim.explicit_state_controller.ExplicitStateController` saves and restores it and holds the
    decision in forced passes.

    Transition table (``dt`` = ``seconds_per_timestep``, ``T_max`` = ``STANDBY_OPERATION_TIME_IN_SECONDS``):

    - ``STANDBY_LOAD`` + any state + ``AT_OR_ABOVE_STANDBY`` -> ``RUNNING``
    - ``STANDBY_LOAD`` + any state + ``BELOW_STANDBY`` -> ``STANDBY``
    - ``STANDBY_AND_OFF_LOAD`` + any state + ``AT_OR_ABOVE_STANDBY`` -> ``RUNNING``
    - ``STANDBY_AND_OFF_LOAD`` + ``RUNNING | STANDBY`` + ``BELOW_STANDBY`` ->
      ``OFF`` if ``T_max <= 0`` else ``XtpTimedStandby(dt)``
    - ``STANDBY_AND_OFF_LOAD`` + ``XtpTimedStandby(elapsed)`` + ``BELOW_STANDBY`` ->
      ``OFF`` if ``elapsed >= T_max`` else ``XtpTimedStandby(elapsed + dt)``
    - ``STANDBY_AND_OFF_LOAD`` + ``OFF`` + ``BELOW_STANDBY`` -> ``OFF``
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    #: Watts per kilowatt, converting the W demand input to kW and the kW battery output back to W.
    WATTS_PER_KILOWATT: ClassVar[float] = 1000.0
    #: Maximum duration the fuel cell is held in timed standby before switching off, in s.
    STANDBY_OPERATION_TIME_IN_SECONDS: ClassVar[float] = 7200.0

    # Inputs
    DemandLoad = "DemandLoad"
    StateOfCharge = "StateOfCharge"

    # Outputs
    PowerFromThird = "PowerFromThird"
    DemandToSystem = "DemandToSystem"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: XTPControllerConfig,
        my_display_config: DisplayConfig | None = None,
    ) -> None:
        """Initialize the XtP L2 controller with its output band and channels.

        Args:
            my_simulation_parameters: Simulation timing parameters, providing ``seconds_per_timestep``.
            config: Output-band and operating-mode configuration for the controlled fuel cell.
            my_display_config: Display metadata for post-processing; defaults to a fresh :class:`DisplayConfig`.
        """
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.xtpcontrollerconfig = config

        self.nom_output = config.nom_output
        self.min_output = config.min_output
        self.max_output = config.max_output
        self.standby_load = config.standby_load
        self.operation_mode = config.operation_mode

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

        self.soc: ComponentInput = self.add_input(
            self.component_name,
            XTPController.StateOfCharge,
            lt.LoadTypes.ANY,
            lt.Units.PERCENT,
            False,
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
        that ``STANDBY_AND_OFF_LOAD`` holds standby for the full :attr:`STANDBY_OPERATION_TIME_IN_SECONDS`
        before switching off if step 0 starts below ``standby_load``. Its command is never published, because
        every step starts with an unforced pass.
        """
        return XTPControllerState(
            machine_state=XtpOperatingPhase.STANDBY,
            command=XtpCommand(demand_to_system_in_kilowatt=0.0, power_from_battery_in_kilowatt=0.0),
        )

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

        Raises:
            ValueError: If ``demand_in_kilowatt`` or ``standby_load_in_kilowatt`` is negative.
        """
        if demand_in_kilowatt < 0.0:
            raise ValueError(f"demand_in_kilowatt must be non-negative, got {demand_in_kilowatt} kW.")
        if standby_load_in_kilowatt < 0.0:
            raise ValueError(f"standby_load_in_kilowatt must be non-negative, got {standby_load_in_kilowatt} kW.")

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
        """Return the next XtP machine state from the previous state, operating mode, and demand regime.

        In ``STANDBY_LOAD`` the controller runs whenever demand is ``AT_OR_ABOVE_STANDBY`` and holds
        timerless ``STANDBY`` otherwise. In ``STANDBY_AND_OFF_LOAD`` an ``AT_OR_ABOVE_STANDBY`` step
        immediately resets any standby timer by moving to ``RUNNING``; a ``BELOW_STANDBY`` step enters
        or advances :class:`XtpTimedStandby` by ``seconds_per_timestep`` until
        ``elapsed_standby_time_in_seconds`` reaches ``max_standby_time_in_seconds``, after which the
        following ``BELOW_STANDBY`` step switches to ``OFF``.

        Args:
            previous_state: Machine state at the start of the step.
            operation_mode: Configured L2 operating law.
            demand_regime: Regime of the current electrical demand.
            seconds_per_timestep: Simulation timestep duration, in s.
            max_standby_time_in_seconds: Maximum timed-standby hold duration before shutdown, in s.

        Returns:
            The next :data:`XtpMachineState`.

        Raises:
            ValueError: If ``seconds_per_timestep`` is not positive, ``max_standby_time_in_seconds`` is
                negative, or ``previous_state`` carries a negative elapsed standby time.
        """
        if seconds_per_timestep <= 0.0:
            raise ValueError(f"seconds_per_timestep must be positive, got {seconds_per_timestep} s.")
        if max_standby_time_in_seconds < 0.0:
            raise ValueError(
                f"max_standby_time_in_seconds must be non-negative, got {max_standby_time_in_seconds} s."
            )
        if isinstance(previous_state, XtpTimedStandby) and previous_state.elapsed_standby_time_in_seconds < 0.0:
            raise ValueError(
                "elapsed_standby_time_in_seconds must be non-negative, "
                f"got {previous_state.elapsed_standby_time_in_seconds} s."
            )

        result: XtpMachineState
        match operation_mode:
            case XtpOperationMode.STANDBY_LOAD:
                match demand_regime:
                    case XtpDemandRegime.AT_OR_ABOVE_STANDBY:
                        result = XtpOperatingPhase.RUNNING
                    case XtpDemandRegime.BELOW_STANDBY:
                        result = XtpOperatingPhase.STANDBY
                    case _:
                        assert_never(demand_regime)
            case XtpOperationMode.STANDBY_AND_OFF_LOAD:
                match previous_state:
                    case XtpOperatingPhase.RUNNING | XtpOperatingPhase.STANDBY:
                        match demand_regime:
                            case XtpDemandRegime.AT_OR_ABOVE_STANDBY:
                                result = XtpOperatingPhase.RUNNING
                            case XtpDemandRegime.BELOW_STANDBY:
                                result = (
                                    XtpOperatingPhase.OFF
                                    if max_standby_time_in_seconds <= 0.0
                                    else XtpTimedStandby(elapsed_standby_time_in_seconds=seconds_per_timestep)
                                )
                            case _:
                                assert_never(demand_regime)
                    case XtpTimedStandby(elapsed_standby_time_in_seconds=elapsed):
                        match demand_regime:
                            case XtpDemandRegime.AT_OR_ABOVE_STANDBY:
                                result = XtpOperatingPhase.RUNNING
                            case XtpDemandRegime.BELOW_STANDBY:
                                result = (
                                    XtpOperatingPhase.OFF
                                    if elapsed >= max_standby_time_in_seconds
                                    else XtpTimedStandby(
                                        elapsed_standby_time_in_seconds=elapsed + seconds_per_timestep
                                    )
                                )
                            case _:
                                assert_never(demand_regime)
                    case XtpOperatingPhase.OFF:
                        match demand_regime:
                            case XtpDemandRegime.AT_OR_ABOVE_STANDBY:
                                result = XtpOperatingPhase.RUNNING
                            case XtpDemandRegime.BELOW_STANDBY:
                                result = XtpOperatingPhase.OFF
                            case _:
                                assert_never(demand_regime)
                    case _:
                        assert_never(previous_state)
            case _:
                assert_never(operation_mode)
        return result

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
        """Evaluate the electrical demand and return the next machine state with its command.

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
            max_standby_time_in_seconds=self.STANDBY_OPERATION_TIME_IN_SECONDS,
        )
        command = self.command_for_state(
            machine_state=next_machine_state,
            demand_in_kilowatt=demand_in_kilowatt,
            standby_load_in_kilowatt=self.standby_load,
        )
        return XTPControllerState(machine_state=next_machine_state, command=command)

    def publish(self, *, stsv: SingleTimeStepValues, state: XTPControllerState) -> None:
        """Write the fuel-cell demand in kW and the battery power in W of the state's command."""
        stsv.set_output_value(
            self.load_from_battery,
            state.command.power_from_battery_in_kilowatt * self.WATTS_PER_KILOWATT,
        )
        stsv.set_output_value(self.demand_to_system, state.command.demand_to_system_in_kilowatt)

    def write_to_report(self) -> list[str]:
        """Return configuration report lines for the XtP controller."""
        return self.xtpcontrollerconfig.get_string_dict()
