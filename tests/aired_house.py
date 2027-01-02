"""A building and the window controller beside it, wired to each other as a house wires them."""

from typing import ClassVar, Dict, List, Optional

from hisim import component as cp
from hisim.components.building import Building
from hisim.components.window_controller import WindowController, WindowControllerConfig, WindowControllerState
from hisim.config import ComponentID


class AiredHouse:
    """A building under test with its window controller, iterating each step to convergence.

    A building that opens no windows (``enable_opening_windows`` off) gets no controller. For example,
    ``AiredHouse(building)`` (or ``AiredHouse(building, 22.0)``) for a building wired to the synthetic day;
    :attr:`components` then need their global indices, and :meth:`simulate` iterates the controller and the
    building from the start of the step until the room air temperature and window open share settle.
    """

    #: Maximum passes per step when iterating the building and window controller to convergence.
    MAXIMUM_PASSES: ClassVar[int] = 40
    #: Convergence tolerance on output changes between consecutive passes.
    CONVERGENCE_TOLERANCE: ClassVar[float] = 1e-12

    #: The controller's inputs that read what the building reads too, by the building's channel attribute.
    SHARED_INPUTS: ClassVar[Dict[str, str]] = {
        WindowController.TemperatureOutside: "temperature_outside_channel",
        WindowController.EffectiveSetHeatingTemperatureInCelsius: "effective_set_heating_temperature_channel",
        WindowController.EffectiveSetCoolingTemperatureInCelsius: "effective_set_cooling_temperature_channel",
        WindowController.HeatingSeason: "heating_season_channel",
    }

    def __init__(self, building: Building, window_closing_temperature_in_celsius: float = 22.0) -> None:
        """Wire a controller to a building whose inputs are wired already.

        Args:
            building: The building.
            window_closing_temperature_in_celsius: The room temperature its occupants air down to, in °C.
        """
        self.building = building
        self.controller: Optional[WindowController] = None
        self.components: List[cp.Component] = [building]
        if not building.buildingconfig.enable_opening_windows:
            return
        config = WindowControllerConfig(
            component_id=ComponentID(name="WindowController"),
            window_closing_temperature_in_celsius=window_closing_temperature_in_celsius,
        )
        self.controller = WindowController(building.my_simulation_parameters, config)
        of_the_building = {output.field_name: output for output in building.outputs}
        for item in self.controller.inputs:
            shared = self.SHARED_INPUTS.get(item.field_name)
            item.source_output = getattr(building, shared).source_output if shared else of_the_building[item.field_name]
        building.window_open_share_of_step_channel.source_output = self.controller.window_open_share_of_step_channel
        self.components = [self.controller, building]

    def start_with_windows(self, open_share_of_step: float) -> None:
        """Let the step before have left the windows open for this share of it, from 0 (shut) to 1."""
        assert self.controller is not None, "a building that opens no windows has no window controller"
        if not 0.0 <= open_share_of_step <= 1.0:
            raise ValueError(f"open_share_of_step must lie between 0 and 1, got {open_share_of_step!r}.")
        self.controller.state_of_last_free_pass = self.controller.state_at_step_start._replace(
            open_share_of_step=open_share_of_step,
            integral_bias=open_share_of_step,
        )
        self.controller.i_save_state()

    @property
    def state_of_the_windows(self) -> WindowControllerState:
        """What the controller decided last, which the next step starts from."""
        assert self.controller is not None, "a building that opens no windows has no window controller"
        return self.controller.state_of_last_free_pass

    def save(self) -> None:
        """Save the states, so that the next step starts where this one ended."""
        for component in self.components:
            component.i_save_state()

    def simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool = False) -> None:
        """Solve one step for the heat that is written on the inputs, iterating until outputs settle.

        A building without a window controller needs one pass; a forced pass runs once with the controller's held
        decision. Otherwise the controller and building iterate from the start of the step until the indoor air
        temperature and window open share change by less than :attr:`CONVERGENCE_TOLERANCE`.
        """
        if self.controller is None or force_convergence:
            for component in self.components:
                component.i_restore_state()
                component.i_simulate(timestep, stsv, force_convergence)
            return
        air_index = self.building.indoor_air_temperature_channel.global_index
        share_index = self.controller.window_open_share_of_step_channel.global_index
        previous_air = stsv.values[air_index]
        previous_share = stsv.values[share_index]
        for pass_index in range(self.MAXIMUM_PASSES):
            for component in self.components:
                component.i_restore_state()
                component.i_simulate(timestep, stsv, False)
            current_air = stsv.values[air_index]
            current_share = stsv.values[share_index]
            if (
                pass_index >= 1
                and abs(current_air - previous_air) <= self.CONVERGENCE_TOLERANCE
                and abs(current_share - previous_share) <= self.CONVERGENCE_TOLERANCE
            ):
                return
            previous_air = current_air
            previous_share = current_share
        raise RuntimeError(
            f"AiredHouse failed to converge at timestep {timestep} within {self.MAXIMUM_PASSES} passes "
            f"(air={previous_air!r}, share={previous_share!r})."
        )

    def outputs(self, stsv: cp.SingleTimeStepValues) -> Dict[str, float]:
        """Return every output of the two by its name."""
        return {output.field_name: stsv.values[output.global_index] for component in self.components for output in component.outputs}
