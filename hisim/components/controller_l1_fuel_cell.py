"""L1 controller of the generic PEM fuel cell: switches it between off, standby and on, and waits out its start-up."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum, IntEnum, unique
from typing import ClassVar, List, Mapping, NamedTuple, assert_never

from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.component import ComponentInput, ComponentOutput, L1ControllerComponent, SingleTimeStepValues
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset
from hisim.contracts.cost_facts import CostRelevance
from hisim.explicit_state_controller import ExplicitStateController
from hisim.simulationparameters import SimulationParameters


@unique
class FuelCellMode(IntEnum):
    """What a demand asks of the cell, and the signal the controller publishes as ``CurrentMode``."""

    #: Asked for by a demand below ``standby_load``.
    OFF = -1
    #: Asked for by a demand from ``standby_load`` to below ``min_output``.
    STANDBY = 0
    #: Asked for by a demand of ``min_output`` or more.
    ON = 1


@unique
class FuelCellPhase(Enum):
    """What the cell is doing during a step."""

    OFF = "off"
    STANDBY = "standby"
    #: Starting from off; it delivers nothing yet.
    COLD_START = "cold start"
    #: Starting from standby; it stays at the standby load meanwhile.
    WARM_START = "warm start"
    ON = "on"


class FuelCellControllerState(NamedTuple):
    """The controller's whole memory: the phase and power it decided for a step, and its counters at the end of it."""

    phase: FuelCellPhase = FuelCellPhase.OFF
    #: What is left of a cold or warm start at the end of the step, in s; 0 in every other phase.
    remaining_start_time_in_seconds: float = 0.0
    #: The power the cell is asked for, in kW.
    power_target_in_kilowatt: float = 0.0
    #: How often the cell was switched from on to off.
    off_count: int = 0
    #: How often the cell was switched from on to standby.
    standby_count: int = 0
    #: The demand above the power target, summed over all steps, in kWh.
    energy_not_provided_in_kilowatt_hour: float = 0.0


@dataclass_json
@dataclass
class FuelCellControllerConfig(ConfigBase):
    """Output band and start-up times the L1 controller drives one fuel cell within.

    The controller asks the cell for the demand it is handed, up to ``max_output``, holds a cell
    that has run at ``standby_load`` when the demand falls below ``min_output``, and waits out
    the warm or cold start before it lets the cell produce again. The machine it is sized to is
    :meth:`preset_pem`'s::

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
    #: Output the cell is held at while it is idle but not switched off, in kW; a demand below it switches the cell
    #: off. Equal to ``min_output``, it leaves no demand that asks for standby.
    standby_load: float = 10.0
    #: Seconds a warm cell needs to reach its nominal output; see ``cold_start_time``.
    warm_start_time: float = 70.0
    #: Seconds a cold cell needs to reach its nominal output. The output is taken to rise evenly, so the cell reaches
    #: ``min_output``, and with it the end of the start-up, after the share ``min_output / nom_output`` of this time:
    #: 1800 s to 100 kW are 180 s to 10 kW.
    cold_start_time: float = 1800.0

    def __post_init__(self) -> None:
        """Refuse an output band or a start time no cell can have.

        Raises:
            ValueError: Unless ``0 < standby_load <= min_output <= max_output``, ``min_output <= nom_output`` and both
                start times are at least 0, all of them finite.
        """
        if not (
            0.0 < self.standby_load <= self.min_output <= self.max_output < math.inf
            and self.min_output <= self.nom_output < math.inf
        ):
            raise ValueError(
                f"{self.component_id.name}: the outputs must be 0 < standby_load <= min_output <= max_output and min_output <= nom_output, "
                f"got standby_load {self.standby_load}, min_output {self.min_output}, max_output {self.max_output} and "
                f"nom_output {self.nom_output} kW."
            )
        if not (0.0 <= self.warm_start_time < math.inf and 0.0 <= self.cold_start_time < math.inf):
            raise ValueError(
                f"{self.component_id.name}: the start times must be at least 0 s and finite, got warm_start_time {self.warm_start_time} "
                f"and cold_start_time {self.cold_start_time} s."
            )

    @preset(note="the 100 kW PEM cell of generic_fuel_cell")
    @classmethod
    def preset_pem(cls, name: str) -> "FuelCellControllerConfig":
        """The controller of the 100 kW PEM cell, running between 10 and 110 kW.

        The field defaults match :meth:`FuelCellConfig.preset_pem` band for band, with a 10 kW
        standby output and start times of 70 s warm and 1800 s cold. As the standby output is the
        minimum output, this machine never goes to standby: below 10 kW it is switched off. The
        preset is named after that machine rather than ``standard``: the band is the cell's, and
        the two are meant to be read together.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            FuelCellControllerConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))


class FuelCellController(ExplicitStateController[FuelCellControllerState], L1ControllerComponent):
    """Switches one fuel cell between off, standby and on so that it follows the electrical demand.

    The demand of the present pass asks for a mode (:class:`FuelCellMode`), :attr:`NEXT_PHASE` gives the phase that
    follows, and :meth:`next_state` adds the start-up time, the power target and the counters. The lifecycle belongs
    to :class:`hisim.explicit_state_controller.ExplicitStateController`.

    A cell that is off stays off until the demand reaches ``min_output``: it is not started only to stand by. A
    start-up lasts the whole steps that cover its time, so the cell never produces too early. For example, the 180 s
    of :meth:`FuelCellControllerConfig.preset_pem` are three steps of 60 s, but one whole step of 900 s; a start-up of
    0 s takes no step. A demand that falls below ``min_output`` ends the start-up, and the next one begins anew.

    ``PowerNotProvided`` is the demand above ``PowerTarget``. What the cell then delivers, for example while its
    output still rises, is the cell's to publish.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    #: Seconds per hour, to turn a power in kW over a step into an energy in kWh.
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0
    #: The phase that follows each phase for each mode the demand asks for. A start-up becomes ``ON`` when its time is up.
    NEXT_PHASE: ClassVar[Mapping[FuelCellPhase, Mapping[FuelCellMode, FuelCellPhase]]] = {
        FuelCellPhase.OFF: {
            FuelCellMode.OFF: FuelCellPhase.OFF,
            FuelCellMode.STANDBY: FuelCellPhase.OFF,
            FuelCellMode.ON: FuelCellPhase.COLD_START,
        },
        FuelCellPhase.COLD_START: {
            FuelCellMode.OFF: FuelCellPhase.OFF,
            FuelCellMode.STANDBY: FuelCellPhase.OFF,
            FuelCellMode.ON: FuelCellPhase.COLD_START,
        },
        FuelCellPhase.STANDBY: {
            FuelCellMode.OFF: FuelCellPhase.OFF,
            FuelCellMode.STANDBY: FuelCellPhase.STANDBY,
            FuelCellMode.ON: FuelCellPhase.WARM_START,
        },
        FuelCellPhase.WARM_START: {
            FuelCellMode.OFF: FuelCellPhase.OFF,
            FuelCellMode.STANDBY: FuelCellPhase.STANDBY,
            FuelCellMode.ON: FuelCellPhase.WARM_START,
        },
        FuelCellPhase.ON: {
            FuelCellMode.OFF: FuelCellPhase.OFF,
            FuelCellMode.STANDBY: FuelCellPhase.STANDBY,
            FuelCellMode.ON: FuelCellPhase.ON,
        },
    }
    #: The signal published in each phase: a starting cell keeps the signal of the phase it starts from.
    MODE_OF_PHASE: ClassVar[Mapping[FuelCellPhase, FuelCellMode]] = {
        FuelCellPhase.OFF: FuelCellMode.OFF,
        FuelCellPhase.COLD_START: FuelCellMode.OFF,
        FuelCellPhase.STANDBY: FuelCellMode.STANDBY,
        FuelCellPhase.WARM_START: FuelCellMode.STANDBY,
        FuelCellPhase.ON: FuelCellMode.ON,
    }

    # Inputs
    DemandProfile = "DemandProfile"

    # Outputs
    CurrentMode = "CurrentMode"
    PowerTarget = "PowerTarget"
    StandbyCount = "StandbyCount"
    PowerNotProvided = "PowerNotProvided"
    OffCount = "OffCount"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: FuelCellControllerConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Build the controller, which starts with the cell off, and declare its input and outputs.

        Args:
            my_simulation_parameters: The simulation parameters, for the step length.
            config: The output band and start-up times of the controlled cell.
            my_display_config: How the component is presented in postprocessing.
        """
        self.my_simulation_parameters = my_simulation_parameters
        self.config: FuelCellControllerConfig = config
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

        self.standby: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.StandbyCount,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="How often the cell was switched from on to standby",
            aggregation=lt.OutputAggregation.LAST,
        )

        self.power_not_provided: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.PowerNotProvided,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KWH,
            output_description="The demand above the power target, summed up from the first step",
            aggregation=lt.OutputAggregation.LAST,
        )

        self.total_off_count: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.OffCount,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="How often the cell was switched from on to off",
            aggregation=lt.OutputAggregation.LAST,
        )

    @staticmethod
    def next_state(
        *,
        state: FuelCellControllerState,
        demand_in_kilowatt: float,
        config: FuelCellControllerConfig,
        seconds_per_timestep: float,
    ) -> FuelCellControllerState:
        """Return the state of a step from the state at its start and the demand.

        For example, a cell that is off, with a 180 s cold start and a demand of 50 kW, is in its cold start during a step
        of 60 s: 120 s are left at the end of the step, the power target is 0 kW and 50 kW for 60 s are not provided.

        Args:
            state: The state at the start of the step.
            demand_in_kilowatt: The electrical demand, at least 0 kW.
            config: The output band and start-up times.
            seconds_per_timestep: The step length, in s.

        Returns:
            The state of the step.
        """
        if demand_in_kilowatt >= config.min_output:
            requested_mode = FuelCellMode.ON
        elif demand_in_kilowatt >= config.standby_load:
            requested_mode = FuelCellMode.STANDBY
        else:
            requested_mode = FuelCellMode.OFF
        phase = FuelCellController.NEXT_PHASE[state.phase][requested_mode]

        remaining_start_time_in_seconds = 0.0
        if phase in (FuelCellPhase.COLD_START, FuelCellPhase.WARM_START):
            if phase is state.phase:
                start_time_in_seconds = state.remaining_start_time_in_seconds
            else:
                full_start_time_in_seconds = config.cold_start_time if phase is FuelCellPhase.COLD_START else config.warm_start_time
                start_time_in_seconds = full_start_time_in_seconds * config.min_output / config.nom_output
            if start_time_in_seconds <= 0.0:
                phase = FuelCellPhase.ON
            remaining_start_time_in_seconds = max(start_time_in_seconds - seconds_per_timestep, 0.0)

        match phase:
            case FuelCellPhase.OFF | FuelCellPhase.COLD_START:
                power_target_in_kilowatt = 0.0
            case FuelCellPhase.STANDBY | FuelCellPhase.WARM_START:
                power_target_in_kilowatt = config.standby_load
            case FuelCellPhase.ON:
                power_target_in_kilowatt = min(demand_in_kilowatt, config.max_output)
            case _:
                assert_never(phase)

        was_on = state.phase is FuelCellPhase.ON
        power_not_provided_in_kilowatt = demand_in_kilowatt - power_target_in_kilowatt
        return FuelCellControllerState(
            phase=phase,
            remaining_start_time_in_seconds=remaining_start_time_in_seconds,
            power_target_in_kilowatt=power_target_in_kilowatt,
            off_count=state.off_count + (was_on and phase is FuelCellPhase.OFF),
            standby_count=state.standby_count + (was_on and phase is FuelCellPhase.STANDBY),
            energy_not_provided_in_kilowatt_hour=state.energy_not_provided_in_kilowatt_hour
            + power_not_provided_in_kilowatt * seconds_per_timestep / FuelCellController.SECONDS_PER_HOUR,
        )

    def initial_state(self) -> FuelCellControllerState:
        """Return the state before the first step: off, with every counter at 0."""
        return FuelCellControllerState()

    def decide(
        self, *, timestep: int, stsv: SingleTimeStepValues, state: FuelCellControllerState
    ) -> FuelCellControllerState:
        """Return the state of the step for the demand of this pass; the demand counts by its size, whatever its sign."""
        return self.next_state(
            state=state,
            demand_in_kilowatt=abs(stsv.get_input_value(self.demand_profile)),
            config=self.config,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
        )

    def publish(self, *, stsv: SingleTimeStepValues, state: FuelCellControllerState) -> None:
        """Write the power target, the mode and the counters of the state."""
        stsv.set_output_value(self.power_target, state.power_target_in_kilowatt)
        stsv.set_output_value(self.current_mode_fuel_cell, self.MODE_OF_PHASE[state.phase])
        stsv.set_output_value(self.power_not_provided, state.energy_not_provided_in_kilowatt_hour)
        stsv.set_output_value(self.total_off_count, state.off_count)
        stsv.set_output_value(self.standby, state.standby_count)

    def i_prepare_simulation(self) -> None:
        """Prepare nothing."""

    def write_to_report(self) -> List[str]:
        """Return the controller's line of the report."""
        return [f"Controller: {self.component_name}"]
