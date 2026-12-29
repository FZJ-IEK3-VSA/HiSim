"""The window controller: when the occupants open the windows of a building, and for how much of a time step."""

import math
from dataclasses import dataclass
from typing import ClassVar, List, NamedTuple, Optional

from dataclasses_json import Undefined, dataclass_json

from hisim import loadtypes as lt
from hisim.component import ComponentConnection, ComponentInput, L1ControllerComponent, SingleTimeStepValues
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset
from hisim.contracts.cost_facts import CostRelevance
from hisim.explicit_state_controller import ExplicitStateController
from hisim.simulationparameters import SimulationParameters


@dataclass_json(undefined=Undefined.RAISE)
@dataclass
class WindowControllerConfig(ConfigBase):
    """Configuration of the window controller: the room temperature the occupants air down to.

    They open the windows once the room is more than :attr:`WindowController.WINDOW_OPENING_MARGIN_IN_KELVIN` above
    both the cooling set temperature of the room thermostat (:class:`hisim.components.room_thermostat.RoomThermostat`)
    and the temperature they air down to (:meth:`aired_temperature_in_celsius`). The named default is
    :meth:`preset_standard`::

        WindowControllerConfig.preset_standard("WindowController")
    """

    MAIN_CLASS = "hisim.components.window_controller.WindowController"

    #: How far above the highest heating set temperature of the season the occupants stop airing in the heating season, in K.
    #: Assumed. At the set temperature itself the heating would replace what the windows let out.
    AIRING_ABOVE_HEATING_IN_KELVIN: ClassVar[float] = 1.0
    #: Plausible indoor air temperature range for ``window_closing_temperature_in_celsius``, in °C.
    MINIMUM_CLOSING_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 0.0
    MAXIMUM_CLOSING_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 50.0

    component_id: ComponentID
    #: The indoor air temperature the occupants air toward, in °C: once open, the windows stay open while the room would
    #: rise above it with shut windows, and in each step only for the share that brings the room to it, at most the
    #: whole step. In the heating season they stop at least 1 K above the highest heating set temperature of the season.
    #: 22 °C is the building's default initial temperature, an estimate.
    window_closing_temperature_in_celsius: float = 22.0

    def require_valid_closing_temperature(self, value: object) -> None:
        """Refuse a closing temperature that is not a finite indoor temperature in °C.

        Raises:
            ValueError: If ``value`` is not a finite number between :attr:`MINIMUM_CLOSING_TEMPERATURE_IN_CELSIUS`
                and :attr:`MAXIMUM_CLOSING_TEMPERATURE_IN_CELSIUS`.
        """
        component_id = self.__dict__.get("component_id")
        label = repr(component_id.name) if component_id is not None else "WindowController"
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not self.MINIMUM_CLOSING_TEMPERATURE_IN_CELSIUS <= value <= self.MAXIMUM_CLOSING_TEMPERATURE_IN_CELSIUS
        ):
            raise ValueError(
                f"The window controller {label} has window_closing_temperature_in_celsius={value!r}, "
                f"which must be a finite temperature between {self.MINIMUM_CLOSING_TEMPERATURE_IN_CELSIUS} "
                f"and {self.MAXIMUM_CLOSING_TEMPERATURE_IN_CELSIUS} °C."
            )

    def __setattr__(self, name: str, value: object) -> None:
        """Validate ``window_closing_temperature_in_celsius`` on construction and reassignment alike."""
        if name == "window_closing_temperature_in_celsius":
            self.require_valid_closing_temperature(value)
        super().__setattr__(name, value)

    def __post_init__(self) -> None:
        """Refuse a closing temperature outside the plausible finite indoor range.

        Raises:
            ValueError: If ``window_closing_temperature_in_celsius`` is not a finite temperature in range.
        """
        self.require_valid_closing_temperature(self.window_closing_temperature_in_celsius)

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "WindowControllerConfig":
        """Return occupants who air the rooms down to 22 °C.

        Args:
            name: Instance name of the controller in the simulation.
        """
        return cls(component_id=ComponentID(name=name))

    def aired_temperature_in_celsius(self, warmest_heating_set_temperature_in_celsius: Optional[float]) -> float:
        """Return the room air temperature the occupants air down to in this step, in °C.

        It is the configured closing temperature, and in the heating season at least
        :attr:`AIRING_ABOVE_HEATING_IN_KELVIN` above the temperature the house is heated up to, so that airing never makes
        the heating run and leaves the heat an energy manager stored in the house. For example, with a 22 °C closing
        temperature they air to 22 °C in a house heated to 20 °C, and to 25 °C in one heated to 24 °C.

        Args:
            warmest_heating_set_temperature_in_celsius: The highest heating set temperature since the heating season
                began, in °C; None outside the season.
        """
        if warmest_heating_set_temperature_in_celsius is None:
            return self.window_closing_temperature_in_celsius
        return max(self.window_closing_temperature_in_celsius, warmest_heating_set_temperature_in_celsius + self.AIRING_ABOVE_HEATING_IN_KELVIN)


class WindowControllerState(NamedTuple):
    """Everything the window controller remembers from one time step to the next, and everything it publishes."""

    #: Whether the occupants have the windows open in this step.
    windows_are_open: bool = False
    #: The share of the step the windows are open, from 0 to 1. Above 0 the next step starts with windows open unless
    #: a cooling device may cool or the outside is not cooler than the room.
    open_share_of_step: float = 0.0
    #: The highest heating set temperature since the heating season began, in °C; None outside the season.
    warmest_heating_set_temperature_in_celsius: Optional[float] = None


class WindowController(ExplicitStateController[WindowControllerState], L1ControllerComponent):
    """Opens the windows of one building when the room is too warm and the outside is cooler, as its occupants do.

    It decides in two parts:

    - Whether the windows are open (:meth:`occupants_have_the_windows_open`). This reads the room at the start of the
      step, the outside, the set temperatures and what the step before left, so it cannot change while the step iterates.
    - For how much of the step (:meth:`window_open_share_of_step`): as much as the room needs to end at the
      temperature the occupants air down to (:meth:`WindowControllerConfig.aired_temperature_in_celsius`). Real
      occupants shut the windows when the room is cool enough; a step of 15 minutes has one share for that.

    For the share it reads two temperatures of the room at the end of the step, with shut and with open windows. The
    building works them out, so no thermal properties of its walls or its air (conductances, capacities, air volume)
    reach this controller—only indoor air temperatures and the cooling-device flag. A pass reads the two temperatures
    of the pass before; the share does not change them, so it settles with the heat of the step.

    The windows are the one device it commands. In a house with a cooling device they stay shut on the days it may
    cool, outside the heating season: side by side, the device would hold the room at the temperature above which the
    windows open, one short step above it would air the room for hours, and the cooling would depend on the length
    of the time step.
    """

    cost_relevance = CostRelevance.FREE_OF_COST
    MODELS_NO_DEVICE: ClassVar[bool] = True

    # Inputs
    TemperatureIndoorAirAtStartOfStepInCelsius: ClassVar[str] = "TemperatureIndoorAirAtStartOfStepInCelsius"
    #: The room air at the end of the step if the windows were shut, and if they were open, for the whole step, in °C.
    TemperatureIndoorAirWithShutWindowsInCelsius: ClassVar[str] = "TemperatureIndoorAirWithShutWindowsInCelsius"
    TemperatureIndoorAirWithOpenWindowsInCelsius: ClassVar[str] = "TemperatureIndoorAirWithOpenWindowsInCelsius"
    #: 1 in a house with a device that can cool the rooms, else 0.
    RoomsHaveACoolingDevice: ClassVar[str] = "RoomsHaveACoolingDevice"
    TemperatureOutside: ClassVar[str] = "TemperatureOutside"
    EffectiveSetHeatingTemperatureInCelsius: ClassVar[str] = "EffectiveSetHeatingTemperatureInCelsius"
    EffectiveSetCoolingTemperatureInCelsius: ClassVar[str] = "EffectiveSetCoolingTemperatureInCelsius"
    #: 1 on a day of the heating season, 0 otherwise, as the heating curve publishes it.
    HeatingSeason: ClassVar[str] = "HeatingSeason"

    # Outputs
    WindowOpenShareOfStep: ClassVar[str] = "WindowOpenShareOfStep"
    OpenWindow: ClassVar[str] = "OpenWindow"

    #: How far above the cooling set temperature the room must be for the occupants to open the windows, in K. A room
    #: that a distribution system cools in the same step ends exactly at the cooling set temperature; without a margin
    #: float noise decides whether the windows open. The margin lies far above that noise and far
    #: above the simulator's convergence tolerance, and far below a temperature anyone would notice.
    WINDOW_OPENING_MARGIN_IN_KELVIN: ClassVar[float] = 0.01

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: WindowControllerConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Build the controller with shut windows and declare its ports.

        Args:
            my_simulation_parameters: The simulation parameters.
            config: The configuration.
            my_display_config: How the component appears in reports.
        """
        self.my_simulation_parameters = my_simulation_parameters
        self.config: WindowControllerConfig = config
        super().__init__(
            name=self.get_component_name(),
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        def temperature_input(name: str) -> ComponentInput:
            """Add a mandatory temperature input, in °C."""
            return self.add_input(self.component_name, name, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, True)

        self.indoor_air_temperature_at_start_of_step_channel = temperature_input(self.TemperatureIndoorAirAtStartOfStepInCelsius)
        self.air_temperature_with_shut_windows_channel = temperature_input(self.TemperatureIndoorAirWithShutWindowsInCelsius)
        self.air_temperature_with_open_windows_channel = temperature_input(self.TemperatureIndoorAirWithOpenWindowsInCelsius)
        self.outside_temperature_channel = temperature_input(self.TemperatureOutside)
        self.effective_set_heating_temperature_channel = temperature_input(self.EffectiveSetHeatingTemperatureInCelsius)
        self.effective_set_cooling_temperature_channel = temperature_input(self.EffectiveSetCoolingTemperatureInCelsius)
        self.rooms_have_a_cooling_device_channel = self.add_input(
            self.component_name, self.RoomsHaveACoolingDevice, lt.LoadTypes.ANY, lt.Units.BINARY, True
        )
        self.heating_season_channel = self.add_input(self.component_name, self.HeatingSeason, lt.LoadTypes.ANY, lt.Units.BINARY, True)
        self.window_open_share_of_step_channel = self.add_output(
            self.component_name, self.WindowOpenShareOfStep, lt.LoadTypes.ANY, lt.Units.FRACTION,
            output_description=(
                "The share of the step the windows are open, from 0 to 1: just enough for the room to end the step at the "
                "temperature the occupants air down to, 1 when the whole step does not reach it, and 0 when the windows are "
                "shut or the room stays at or below that temperature without airing."
            ),
        )
        self.open_window_channel = self.add_output(
            self.component_name, self.OpenWindow, lt.LoadTypes.ANY, lt.Units.BINARY,
            output_description="1 in a step in which the occupants have the windows open, else 0.",
        )
        self.add_default_connections(self.get_default_connections_from_building())
        self.add_default_connections(self.get_default_connections_from_weather())
        self.add_default_connections(self.get_default_connections_from_room_thermostat())
        self.add_default_connections(self.get_default_connections_from_heating_curve())

    @classmethod
    def get_default_connections_from_building(cls) -> List[ComponentConnection]:
        """Return the connections of the room's three temperatures and of whether a device can cool it."""
        return [
            ComponentConnection(name, "Building", name)
            for name in (
                cls.TemperatureIndoorAirAtStartOfStepInCelsius,
                cls.TemperatureIndoorAirWithShutWindowsInCelsius,
                cls.TemperatureIndoorAirWithOpenWindowsInCelsius,
                cls.RoomsHaveACoolingDevice,
            )
        ]

    @classmethod
    def get_default_connections_from_weather(cls) -> List[ComponentConnection]:
        """Return the connection of the outside temperature."""
        return [ComponentConnection(cls.TemperatureOutside, "Weather", cls.TemperatureOutside)]

    @classmethod
    def get_default_connections_from_room_thermostat(cls) -> List[ComponentConnection]:
        """Return the connections of the effective heating and cooling set temperatures."""
        return [
            ComponentConnection(name, "RoomThermostat", name)
            for name in (cls.EffectiveSetHeatingTemperatureInCelsius, cls.EffectiveSetCoolingTemperatureInCelsius)
        ]

    @classmethod
    def get_default_connections_from_heating_curve(cls) -> List[ComponentConnection]:
        """Return the connection of the heating season."""
        return [ComponentConnection(cls.HeatingSeason, "HeatingCurveController", cls.HeatingSeason)]

    @staticmethod
    def warmest_heating_set_temperature_in_celsius(
        *, is_heating_season: bool, set_heating_temperature_in_celsius: float, warmest_before_in_celsius: Optional[float]
    ) -> Optional[float]:
        """Return the highest heating set temperature since the heating season began, in °C; None outside the season.

        The occupants measure by it whether the room is too warm: an energy manager raises the set temperature while there
        is surplus electricity, and when it takes the raise back the house still holds the heat it was told to store. For
        example, after a raise from 22 to 24 °C it stays 24 °C, and airing leaves the stored heat in the house. The next
        season starts anew. A night setback does not count, because it only lowers the set temperature.

        Args:
            is_heating_season: Whether this day belongs to the heating season.
            set_heating_temperature_in_celsius: The effective heating set temperature of this step, in °C.
            warmest_before_in_celsius: The value at the start of the step, in °C; None outside the season.
        """
        if not is_heating_season:
            return None
        if warmest_before_in_celsius is None:
            return set_heating_temperature_in_celsius
        return max(set_heating_temperature_in_celsius, warmest_before_in_celsius)

    @classmethod
    def occupants_have_the_windows_open(
        cls,
        *,
        windows_were_open: bool,
        a_device_may_cool: bool,
        aired_temperature_in_celsius: float,
        set_cooling_temperature_in_celsius: float,
        indoor_air_temperature_in_celsius: float,
        outside_temperature_in_celsius: float,
    ) -> bool:
        """Return whether the occupants have the windows open in this step.

        They open them when the room is more than :attr:`WINDOW_OPENING_MARGIN_IN_KELVIN` above the cooling set
        temperature and above the temperature they air down to. Once open, the windows stay open below it too, as long as the previous step left them open
        (:attr:`WindowControllerState.open_share_of_step`). Open or not, they are shut on a day a device may cool and when the outside
        is not cooler than the room.
        For example, with a 22 °C closing temperature, a 25 °C cooling set temperature and 18 °C outside, the windows
        open at 25.5 °C, are still open at 22 °C and do not open at 24 °C. With a 20 °C cooling set temperature they open
        above 22.01 °C.

        The previous step leaves them open while the room would rise above the aired temperature with shut windows.
        The room air itself cannot decide that: airing holds it at the aired temperature while the walls are still
        warm, and shut windows would let it rise at once. Every argument is fixed when the step starts or a signal,
        so the room's own reaction to the heating or to the airing cannot flip the answer between the passes.

        Args:
            windows_were_open: Whether the previous step left the windows open.
            a_device_may_cool: Whether the house has a cooling device and the day is outside the heating season. In the
                season such a device rests, and the occupants air as in any house.
            aired_temperature_in_celsius: The room air temperature the occupants air down to in this step, in °C: the
                configured closing temperature, or a higher one in the heating season.
            set_cooling_temperature_in_celsius: The cooling set temperature, in °C.
            indoor_air_temperature_in_celsius: The indoor air temperature at the start of the step, in °C.
            outside_temperature_in_celsius: The outside temperature, in °C.
        """
        return (
            not a_device_may_cool
            and outside_temperature_in_celsius < indoor_air_temperature_in_celsius
            and (
                windows_were_open
                or max(set_cooling_temperature_in_celsius, aired_temperature_in_celsius) < indoor_air_temperature_in_celsius - cls.WINDOW_OPENING_MARGIN_IN_KELVIN
            )
        )

    @staticmethod
    def window_open_share_of_step(
        *,
        air_temperature_with_shut_windows_in_celsius: float,
        air_temperature_with_open_windows_in_celsius: float,
        window_closing_temperature_in_celsius: float,
        outside_temperature_in_celsius: float,
    ) -> float:
        """Return the share of the step the windows are open so that the room air ends at the closing temperature.

        For example, a room that would reach 26 °C with shut and 20 °C with fully open windows, with 14 °C outside,
        ends at 22 °C when the windows are open for half the step.

        The heat the house gives to the air is taken as proportional to how far the air lies below its temperature with
        shut windows. It equals the heat airing removes, which is proportional to the share and
        to the air temperature above the outside. Written for the whole step and for the closing temperature, the two
        balances leave the share as a ratio of temperature differences. It is exact for a house that is linear within one
        step, as HiSim's building is; another house ends the step near the closing temperature.

        Args:
            air_temperature_with_shut_windows_in_celsius: The step's room air temperature without airing, in °C.
            air_temperature_with_open_windows_in_celsius: The step's room air temperature with the windows fully open
                for the whole step, in °C.
            window_closing_temperature_in_celsius: The room air temperature the occupants air toward, in °C.
            outside_temperature_in_celsius: The outside air temperature, in °C.

        Returns:
            The share, dimensionless from 0 to 1: 0 when the room stays at or below the closing temperature without
            airing, when open windows would not cool it, or on a first pass whose sampled outside lies above the
            open-window air while below the closing temperature; 1 when even the whole step does not reach the closing
            temperature or when a first pass samples outside air at or above the closing temperature.
        """
        shut = air_temperature_with_shut_windows_in_celsius
        fully_open = air_temperature_with_open_windows_in_celsius
        closing = window_closing_temperature_in_celsius
        if shut <= closing or fully_open >= shut:
            return 0.0
        # The first pass of a step pairs the outside of this step with the room of the step before, so the outside can lie
        # above the closing temperature or above the fully open room, which it never does in the passes after it.
        if fully_open >= closing or outside_temperature_in_celsius >= closing:
            return 1.0
        share = (
            (shut - closing)
            / (closing - outside_temperature_in_celsius)
            * (fully_open - outside_temperature_in_celsius)
            / (shut - fully_open)
        )
        if share < 0.0:
            return 0.0
        if share > 1.0:
            return 1.0
        return share

    def initial_state(self) -> WindowControllerState:
        """Return shut windows in a house that has not been heated yet."""
        return WindowControllerState()

    def decide(self, *, timestep: int, stsv: SingleTimeStepValues, state: WindowControllerState) -> WindowControllerState:
        """Return whether and for how much of the step the windows are open, for the room of this pass.

        Args:
            timestep: The step.
            stsv: The values of the pass.
            state: The state at the end of the step before.
        """
        is_heating_season = stsv.get_input_value(self.heating_season_channel) > 0.5
        outside_temperature_in_celsius = stsv.get_input_value(self.outside_temperature_channel)
        warmest_heating_set_temperature_in_celsius = self.warmest_heating_set_temperature_in_celsius(
            is_heating_season=is_heating_season,
            set_heating_temperature_in_celsius=stsv.get_input_value(self.effective_set_heating_temperature_channel),
            warmest_before_in_celsius=state.warmest_heating_set_temperature_in_celsius,
        )
        aired_temperature_in_celsius = self.config.aired_temperature_in_celsius(warmest_heating_set_temperature_in_celsius)
        windows_are_open = self.occupants_have_the_windows_open(
            windows_were_open=state.open_share_of_step > 0.0,
            a_device_may_cool=not is_heating_season and stsv.get_input_value(self.rooms_have_a_cooling_device_channel) > 0.5,
            aired_temperature_in_celsius=aired_temperature_in_celsius,
            set_cooling_temperature_in_celsius=stsv.get_input_value(self.effective_set_cooling_temperature_channel),
            indoor_air_temperature_in_celsius=stsv.get_input_value(self.indoor_air_temperature_at_start_of_step_channel),
            outside_temperature_in_celsius=outside_temperature_in_celsius,
        )
        open_share_of_step = 0.0
        if windows_are_open:
            open_share_of_step = self.window_open_share_of_step(
                air_temperature_with_shut_windows_in_celsius=stsv.get_input_value(self.air_temperature_with_shut_windows_channel),
                air_temperature_with_open_windows_in_celsius=stsv.get_input_value(self.air_temperature_with_open_windows_channel),
                window_closing_temperature_in_celsius=aired_temperature_in_celsius,
                outside_temperature_in_celsius=outside_temperature_in_celsius,
            )
        return WindowControllerState(
            windows_are_open=windows_are_open,
            open_share_of_step=open_share_of_step,
            warmest_heating_set_temperature_in_celsius=warmest_heating_set_temperature_in_celsius,
        )

    def publish(self, *, stsv: SingleTimeStepValues, state: WindowControllerState) -> None:
        """Write the share of the step the windows are open, and whether they are open.

        Args:
            stsv: The values of the pass.
            state: The state whose outputs are written.
        """
        stsv.set_output_value(self.window_open_share_of_step_channel, state.open_share_of_step)
        stsv.set_output_value(self.open_window_channel, 1.0 if state.windows_are_open else 0.0)

    def i_prepare_simulation(self) -> None:
        """Do nothing: the controller has nothing to prepare."""

    def write_to_report(self) -> List[str]:
        """Return the configuration for the report."""
        return self.config.get_string_dict()
