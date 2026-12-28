"""L1 controller and explicit state machine for the generic hydrogen electrolyzer."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum, IntEnum, unique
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
class ElectrolyzerTargetMode(IntEnum):
    """What the offered load asks of the electrolyzer, and the signal the controller publishes as ``CurrentMode``."""

    #: Asked for by an offer below ``standby_load``.
    OFF = -1
    #: Asked for by an offer from ``standby_load`` to below ``min_load``.
    STANDBY = 0
    #: Asked for by an offer of ``min_load`` or more.
    ON = 1


@unique
class ElectrolyzerPhase(Enum):
    """What the electrolyzer is doing during a step; a start-up is :class:`StartingFromOff` or :class:`StartingFromStandby`."""

    OFF = "OFF"
    STANDBY = "STANDBY"
    ON = "ON"
    #: The first step after ``ON`` in which it is off; the controller counts it.
    SWITCHING_OFF = "SwitchingOFF"
    #: The first step after ``ON`` in which it stands by; the controller counts it.
    SWITCHING_STANDBY = "SwitchingSTANDBY"


class StartingFromOff(NamedTuple):
    """The electrolyzer starts from off; it draws nothing yet."""

    #: What was left of the start-up at the start of the step, in s.
    remaining_start_time_in_seconds: float


class StartingFromStandby(NamedTuple):
    """The electrolyzer starts from standby; it stays at the standby load meanwhile."""

    #: What was left of the start-up at the start of the step, in s.
    remaining_start_time_in_seconds: float


#: Tagged-union state of the electrolyzer controller's state machine.
ElectrolyzerMachineState = Union[ElectrolyzerPhase, StartingFromOff, StartingFromStandby]


class ElectrolyzerLoadEvaluation(NamedTuple):
    """What one step's offered load asks for."""

    target_mode: ElectrolyzerTargetMode
    #: The offered load, at most ``max_load``, in kW; the electrolyzer gets it while it is ``ON``.
    target_load_in_kilowatt: float


class ElectrolyzerCommand(NamedTuple):
    """What the controller asks of the electrolyzer in one step."""

    #: The load the electrolyzer is given, in kW.
    distributed_load_in_kilowatt: float
    #: The signal published as ``CurrentMode``.
    mode_signal: ElectrolyzerTargetMode


class ElectrolyzerControllerState(NamedTuple):
    """Complete immutable state of :class:`ElectrolyzerController` across timesteps.

    The published command is not part of it: it follows from the machine state and the target load
    (:meth:`ElectrolyzerController.command_for_state`), so command and machine state always agree. A ``NamedTuple`` is
    cheap to build in every pass.
    """

    #: What the electrolyzer does during the step.
    machine_state: ElectrolyzerMachineState
    #: How often the electrolyzer was switched from on to off.
    off_count: int = 0
    #: How often the electrolyzer was switched from on to standby.
    standby_count: int = 0
    #: The offered electricity the electrolyzer was not given, summed over all steps, in kWh.
    curtailed_energy_in_kilowatt_hour: float = 0.0
    #: The offered load, at most ``max_load``, in kW; the electrolyzer gets it while the machine state is ``ON``.
    target_load_in_kilowatt: float = 0.0


@dataclass_json
@dataclass
class ElectrolyzerControllerConfig(ConfigBase):
    """Load band and start-up times the L1 controller drives one electrolyzer within.

    The controller gives the machine the load it is offered, up to ``max_load``. It holds a
    machine that has run at ``standby_load`` when the offer falls below ``min_load``, and waits
    out the warm or cold start before it lets the machine produce again. Every figure is a
    property of the machine rather than of the scenario, so a controller is usually built from
    the same manufacturer-table row the electrolyzer itself is built from::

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
    #: Load the machine draws while it stands by, in kW; an offer below it switches the machine off.
    standby_load: float = 5.0
    #: Seconds a warm machine needs to reach its nominal load; see ``cold_start_time``.
    warm_start_time: float = 70.0
    #: Seconds a cold machine needs to reach its nominal load. The load is taken to rise evenly, so the machine reaches
    #: ``min_load``, and with it the end of the start-up, after the share ``min_load / nom_load`` of this time:
    #: 1800 s to 100 kW are 180 s to 10 kW.
    cold_start_time: float = 1800.0

    def __post_init__(self) -> None:
        """Refuse a load band or a start time no machine can have.

        A row of the manufacturer table may hold no standby load; :meth:`for_device` is refused here for such a device.

        Raises:
            ValueError: Unless ``0 < standby_load <= min_load <= nom_load <= max_load`` and both start times are at
                least 0, all of them stated and finite.
        """
        if self.standby_load is None:
            raise ValueError(f"{self.component_id.name}: the standby_load of the electrolyzer is not known; state it in kW.")
        if not 0.0 < self.standby_load <= self.min_load <= self.nom_load <= self.max_load < math.inf:
            raise ValueError(
                f"{self.component_id.name}: the loads must be 0 < standby_load <= min_load <= nom_load <= max_load, got "
                f"standby_load {self.standby_load}, min_load {self.min_load}, nom_load {self.nom_load} and max_load {self.max_load} kW."
            )
        if not (0.0 <= self.warm_start_time < math.inf and 0.0 <= self.cold_start_time < math.inf):
            raise ValueError(
                f"{self.component_id.name}: the start times must be at least 0 s and finite, got warm_start_time {self.warm_start_time} "
                f"and cold_start_time {self.cold_start_time} s."
            )

    @preset(note="a 100 kW machine between 10 and 110 kW")
    @classmethod
    def preset_standard(cls, name: str) -> "ElectrolyzerControllerConfig":
        """The controller of the 100 kW electrolyzer the field defaults describe.

        They are an assumption: no data sheet or standard stands behind them. For a real machine
        use :meth:`for_device`.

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
            ValueError: If no device of that name is in the table, its row lacks one of the six
                fields this controller reads, or the row's loads are not a band, for example
                because its standby load is not known.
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
    """Switches one electrolyzer between off, standby and on so that it takes the load it is offered.

    In each step :meth:`evaluate_load` says what the offered load asks for, :meth:`next_state` what the electrolyzer
    then does, and :meth:`command_for_state` which load and signal it is given. The lifecycle belongs to
    :class:`~hisim.explicit_state_controller.ExplicitStateController`.

    An electrolyzer that is off stays off until the offer reaches ``min_load``: it is not started only to stand by. A
    start-up lasts ``cold_start_time`` or ``warm_start_time`` times ``min_load / nom_load``, rounded to the nearest
    whole number of steps: 125 s are two steps of 60 s and no step of 900 s, 600 s are ten steps and one. This keeps
    a run at 900 s within 1 % of the run at 60 s; rounded up or down, the difference is larger. An offer that falls
    below ``min_load`` ends the start-up, and the next one begins anew.

    ``CurtailedLoad`` is the energy of the offered load above ``DistributedLoad``, also while the electrolyzer is off or starts.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    # Inputs
    #: The electrical power offered to the electrolyzer, in W; the controller's loads are in kW.
    ProvidedLoadInWatt: str = "ProvidedLoadInWatt"
    #: Watts per kilowatt: the offered power is read in W and compared with the loads in kW.
    WATTS_PER_KILOWATT: ClassVar[float] = 1000.0
    #: Seconds per hour, to turn a power in kW over a step into an energy in kWh.
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0

    # Outputs
    DistributedLoad: str = "DistributedLoad"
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
            config: Load band and start-up times of the controlled electrolyzer.
            my_display_config: Display metadata for post-processing; defaults to an empty :class:`DisplayConfig`.
        """
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.controllerconfig: ElectrolyzerControllerConfig = config

        self.min_load: float = config.min_load
        self.max_load: float = config.max_load
        self.standby_load: float = config.standby_load
        self.warm_start_time_to_min_in_seconds: float = config.warm_start_time * (config.min_load / config.nom_load)
        self.cold_start_time_to_min_in_seconds: float = config.cold_start_time * (config.min_load / config.nom_load)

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
            output_description="The offered electricity the electrolyzer is not given, summed up from the first step",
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
        """Return what an offered load asks for.

        For example, with a band of 10, 20 and 110 kW, an offer of 125 kW asks for ``ON`` at 110 kW, one of 15 kW for
        ``STANDBY`` at 10 kW and one of 5 kW for ``OFF``.

        Args:
            offered_load_in_kilowatt: The offered electrical load.
            min_load_in_kilowatt: The lowest load the electrolyzer runs at.
            max_load_in_kilowatt: The highest load it takes.
            standby_load_in_kilowatt: The load it draws while it stands by.

        Returns:
            The mode asked for and the load that goes with it.

        Raises:
            ValueError: If the offered load is negative or not a number: a source offers power, it never draws it here.
        """
        if not offered_load_in_kilowatt >= 0.0:
            raise ValueError(f"The load offered to the electrolyzer must be at least 0 kW, got {offered_load_in_kilowatt} kW.")
        if offered_load_in_kilowatt >= min_load_in_kilowatt:
            return ElectrolyzerLoadEvaluation(ElectrolyzerTargetMode.ON, min(offered_load_in_kilowatt, max_load_in_kilowatt))
        if offered_load_in_kilowatt >= standby_load_in_kilowatt:
            return ElectrolyzerLoadEvaluation(ElectrolyzerTargetMode.STANDBY, standby_load_in_kilowatt)
        return ElectrolyzerLoadEvaluation(ElectrolyzerTargetMode.OFF, 0.0)

    @staticmethod
    def next_state(
        *,
        previous_state: ElectrolyzerMachineState,
        target_mode: ElectrolyzerTargetMode,
        seconds_per_timestep: float,
        cold_start_time_to_min_in_seconds: float,
        warm_start_time_to_min_in_seconds: float,
    ) -> ElectrolyzerMachineState:
        """Return what the electrolyzer does in a step, from what it did in the step before and the mode asked for.

        For example, an electrolyzer that is off and asked to run, with a cold start of 180 s, is
        ``StartingFromOff(180.0)`` in the first step of 60 s, ``StartingFromOff(60.0)`` in the third and ``ON`` in the
        fourth.

        Args:
            previous_state: What the electrolyzer did in the step before.
            target_mode: The mode the offered load asks for.
            seconds_per_timestep: The step length, in s.
            cold_start_time_to_min_in_seconds: How long a start from off takes to reach the minimum load, in s.
            warm_start_time_to_min_in_seconds: The same for a start from standby, in s.

        Returns:
            The state of the step.
        """
        if target_mode is ElectrolyzerTargetMode.OFF:
            return ElectrolyzerPhase.SWITCHING_OFF if previous_state is ElectrolyzerPhase.ON else ElectrolyzerPhase.OFF

        is_asked_to_run = target_mode is ElectrolyzerTargetMode.ON
        start: type[StartingFromOff] | type[StartingFromStandby]
        match previous_state:
            case ElectrolyzerPhase.ON:
                return ElectrolyzerPhase.ON if is_asked_to_run else ElectrolyzerPhase.SWITCHING_STANDBY
            case ElectrolyzerPhase.OFF | ElectrolyzerPhase.SWITCHING_OFF:
                start, remaining_in_seconds = StartingFromOff, cold_start_time_to_min_in_seconds
            case StartingFromOff():
                start, remaining_in_seconds = StartingFromOff, previous_state.remaining_start_time_in_seconds - seconds_per_timestep
            case ElectrolyzerPhase.STANDBY | ElectrolyzerPhase.SWITCHING_STANDBY:
                start, remaining_in_seconds = StartingFromStandby, warm_start_time_to_min_in_seconds
            case StartingFromStandby():
                start, remaining_in_seconds = StartingFromStandby, previous_state.remaining_start_time_in_seconds - seconds_per_timestep
            case _:
                assert_never(previous_state)
        if not is_asked_to_run:
            return ElectrolyzerPhase.OFF if start is StartingFromOff else ElectrolyzerPhase.STANDBY
        # Another step of start-up only if at least half of it is needed: the time is rounded to the nearest whole step.
        return start(remaining_in_seconds) if remaining_in_seconds >= seconds_per_timestep / 2 else ElectrolyzerPhase.ON

    @staticmethod
    def command_for_state(
        *,
        machine_state: ElectrolyzerMachineState,
        target_load_in_kilowatt: float,
        standby_load_in_kilowatt: float,
    ) -> ElectrolyzerCommand:
        """Return the load and the signal the electrolyzer is given in a state.

        A starting electrolyzer keeps the load and the signal of the state it starts from.

        Args:
            machine_state: What the electrolyzer does in the step.
            target_load_in_kilowatt: The load it is given while it is ``ON``.
            standby_load_in_kilowatt: The load it draws while it stands by.

        Returns:
            The command.
        """
        match machine_state:
            case ElectrolyzerPhase.OFF | ElectrolyzerPhase.SWITCHING_OFF | StartingFromOff():
                return ElectrolyzerCommand(0.0, ElectrolyzerTargetMode.OFF)
            case ElectrolyzerPhase.STANDBY | ElectrolyzerPhase.SWITCHING_STANDBY | StartingFromStandby():
                return ElectrolyzerCommand(standby_load_in_kilowatt, ElectrolyzerTargetMode.STANDBY)
            case ElectrolyzerPhase.ON:
                return ElectrolyzerCommand(target_load_in_kilowatt, ElectrolyzerTargetMode.ON)
            case _:
                assert_never(machine_state)

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""

    def decide(
        self, *, timestep: int, stsv: SingleTimeStepValues, state: ElectrolyzerControllerState
    ) -> ElectrolyzerControllerState:
        """Return the state that follows from the offered load, with the advanced counters.

        Args:
            timestep: The step; not used.
            stsv: The values of the pass, with the offered load in W.
            state: The state at the start of the step.

        Returns:
            The state of this pass.
        """
        offered_load_in_kilowatt = stsv.get_input_value(self.load_input) / self.WATTS_PER_KILOWATT
        evaluation = self.evaluate_load(
            offered_load_in_kilowatt=offered_load_in_kilowatt,
            min_load_in_kilowatt=self.min_load,
            max_load_in_kilowatt=self.max_load,
            standby_load_in_kilowatt=self.standby_load,
        )
        machine_state = self.next_state(
            previous_state=state.machine_state,
            target_mode=evaluation.target_mode,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
            cold_start_time_to_min_in_seconds=self.cold_start_time_to_min_in_seconds,
            warm_start_time_to_min_in_seconds=self.warm_start_time_to_min_in_seconds,
        )
        command = self.command_for_state(
            machine_state=machine_state,
            target_load_in_kilowatt=evaluation.target_load_in_kilowatt,
            standby_load_in_kilowatt=self.standby_load,
        )
        curtailed_load_in_kilowatt = offered_load_in_kilowatt - command.distributed_load_in_kilowatt
        return ElectrolyzerControllerState(
            machine_state=machine_state,
            off_count=state.off_count + (machine_state is ElectrolyzerPhase.SWITCHING_OFF),
            standby_count=state.standby_count + (machine_state is ElectrolyzerPhase.SWITCHING_STANDBY),
            curtailed_energy_in_kilowatt_hour=state.curtailed_energy_in_kilowatt_hour
            + curtailed_load_in_kilowatt * self.my_simulation_parameters.seconds_per_timestep / self.SECONDS_PER_HOUR,
            target_load_in_kilowatt=evaluation.target_load_in_kilowatt,
        )

    def publish(self, *, stsv: SingleTimeStepValues, state: ElectrolyzerControllerState) -> None:
        """Write the command that follows from the state, and its counters."""
        command = self.command_for_state(
            machine_state=state.machine_state,
            target_load_in_kilowatt=state.target_load_in_kilowatt,
            standby_load_in_kilowatt=self.standby_load,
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
