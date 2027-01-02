"""The window controller: when the occupants open the windows of a building, and for how much of a time step."""

import math
from dataclasses import dataclass, field
from typing import Any, ClassVar, List, NamedTuple, Optional, Tuple

from dataclasses_json import Undefined, config as json_config, dataclass_json

from hisim import loadtypes as lt
from hisim.component import ComponentConnection, ComponentInput, L1ControllerComponent, SingleTimeStepValues
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset
from hisim.contracts.cost_facts import CostRelevance
from hisim.explicit_state_controller import ExplicitStateController
from hisim.simulationparameters import SimulationParameters


def _decode_closing_temperature(value: object) -> float:
    """Decode ``window_closing_temperature_in_celsius`` strictly before ``dataclasses_json`` coerces booleans.

    Raises:
        ValueError: If ``value`` is a ``bool``, not a number, overflows ``float``, or lies outside the plausible
            finite indoor range.
    """
    return WindowControllerConfig._validate_closing_temperature(value, label="'WindowController'")  # pylint: disable=protected-access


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
    #: The indoor air temperature the occupants air toward, in °C: once open, the controller modulates the open share
    #: of each step toward it by a proportional-integral law on current-step indoor and outdoor air temperatures and
    #: winds the share down to shut as the room cools below it. In the heating season they stop at least 1 K above the
    #: highest heating set temperature of the season. 22 °C is the building's default initial temperature, an estimate.
    window_closing_temperature_in_celsius: float = field(
        default=22.0,
        metadata={
            **json_config(decoder=_decode_closing_temperature),
            "minimum": MINIMUM_CLOSING_TEMPERATURE_IN_CELSIUS,
            "maximum": MAXIMUM_CLOSING_TEMPERATURE_IN_CELSIUS,
        },
    )

    @classmethod
    def _validate_closing_temperature(cls, value: object, *, label: str) -> float:
        """Refuse a closing temperature that is not a finite indoor temperature in °C and return it as a ``float``."""
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(
                f"The window controller {label} has window_closing_temperature_in_celsius={value!r}, "
                f"which must be a finite temperature between {cls.MINIMUM_CLOSING_TEMPERATURE_IN_CELSIUS} "
                f"and {cls.MAXIMUM_CLOSING_TEMPERATURE_IN_CELSIUS} °C."
            )
        try:
            numeric = float(value)
        except OverflowError as error:
            raise ValueError(
                f"The window controller {label} has window_closing_temperature_in_celsius={value!r}, "
                f"which must be a finite temperature between {cls.MINIMUM_CLOSING_TEMPERATURE_IN_CELSIUS} "
                f"and {cls.MAXIMUM_CLOSING_TEMPERATURE_IN_CELSIUS} °C."
            ) from error
        if not cls.MINIMUM_CLOSING_TEMPERATURE_IN_CELSIUS <= numeric <= cls.MAXIMUM_CLOSING_TEMPERATURE_IN_CELSIUS:
            raise ValueError(
                f"The window controller {label} has window_closing_temperature_in_celsius={value!r}, "
                f"which must be a finite temperature between {cls.MINIMUM_CLOSING_TEMPERATURE_IN_CELSIUS} "
                f"and {cls.MAXIMUM_CLOSING_TEMPERATURE_IN_CELSIUS} °C."
            )
        return numeric

    def __setattr__(self, name: str, value: object) -> None:
        """Validate ``window_closing_temperature_in_celsius`` once on construction and on every reassignment."""
        if name == "window_closing_temperature_in_celsius":
            component_id = self.__dict__.get("component_id")
            label = repr(component_id.name) if component_id is not None else "'WindowController'"
            value = self._validate_closing_temperature(value, label=label)
        super().__setattr__(name, value)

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
        return max(
            self.window_closing_temperature_in_celsius,
            warmest_heating_set_temperature_in_celsius + self.AIRING_ABOVE_HEATING_IN_KELVIN,
        )


class _WindowControllerStateFields(NamedTuple):
    """Tuple layout of :class:`WindowControllerState`."""

    #: The share of the step the windows are open, from 0 to 1.
    open_share_of_step: float = 0.0
    #: Dimensionless integral opening bias carried into the next step, in ``[0, 1]``; 0 when windows shut.
    integral_bias: float = 0.0
    #: The highest heating set temperature since the heating season began, in °C; None outside the season.
    warmest_heating_set_temperature_in_celsius: Optional[float] = None


class WindowControllerState(_WindowControllerStateFields):
    """Everything the window controller remembers from one time step to the next, and everything it publishes."""

    def __new__(
        cls,
        open_share_of_step: float = 0.0,
        integral_bias: float = 0.0,
        warmest_heating_set_temperature_in_celsius: Optional[float] = None,
    ) -> "WindowControllerState":
        """Construct a state after enforcing share, integral, and heating-memory invariants."""
        if isinstance(open_share_of_step, bool) or not 0.0 <= open_share_of_step <= 1.0:
            raise ValueError(f"WindowControllerState.open_share_of_step must be in [0, 1], got {open_share_of_step!r}.")
        if isinstance(integral_bias, bool) or not 0.0 <= integral_bias <= 1.0:
            raise ValueError(f"WindowControllerState.integral_bias must be in [0, 1], got {integral_bias!r}.")
        if open_share_of_step == 0.0 and integral_bias != 0.0:
            raise ValueError(
                f"WindowControllerState.integral_bias must be 0.0 when windows are shut, got {integral_bias!r}."
            )
        if warmest_heating_set_temperature_in_celsius is not None and (
            isinstance(warmest_heating_set_temperature_in_celsius, bool)
            or not -math.inf < warmest_heating_set_temperature_in_celsius < math.inf
        ):
            raise ValueError(
                "WindowControllerState.warmest_heating_set_temperature_in_celsius must be a finite number or None, "
                f"got {warmest_heating_set_temperature_in_celsius!r}."
            )
        return super().__new__(cls, open_share_of_step, integral_bias, warmest_heating_set_temperature_in_celsius)

    @property
    def windows_are_open(self) -> bool:
        """Whether the occupants have the windows open in this step."""
        return self.open_share_of_step > 0.0

    def _replace(self, **kwargs: Any) -> "WindowControllerState":  # type: ignore[override]  # pylint: disable=arguments-differ
        """Return a new state with selected fields replaced, re-enforcing invariants."""
        return type(self)(**{**self._asdict(), **kwargs})


class WindowController(ExplicitStateController[WindowControllerState], L1ControllerComponent):
    """Opens the windows of one single-zone building when the room is too warm and the outside is cooler.

    One ``WindowController`` serves one single-zone :class:`~hisim.components.building.Building` (the ISO 13790
    5R1C model has one indoor air node and one building-wide opening share).

    It decides in two parts from the building's physical temperatures, the weather, the thermostat's effective band
    and the heating season:

    - Whether the occupants may air (:meth:`occupants_have_the_windows_open`). This reads the indoor air at the start
      of the step, the outside temperature, the thermostat's effective band, the heating season, whether a cooling
      device is installed, and whether the previous step left the windows open, so heating within a step cannot flip
      the opening latch.
    - For how much of the step (:meth:`window_opening_step`): a proportional-integral law on the normalized cooling
      error ``(T_air - T_aired) / (T_air - T_out)`` using the current-step indoor and outdoor air temperatures.
      Normalizing by ``T_air - T_out`` makes the loop gain dimensionless and independent of outdoor temperature and
      building size, so plain fixed-point iteration contracts in a few passes with zero pass-to-pass memory, keeping
      ``decide`` a pure function of its inputs and ``state_at_step_start``.

    The windows are the one device it commands. In a house with a cooling device they stay shut on the days it may
    cool, outside the heating season: side by side, the device would hold the room at the cooling set point while
    airing would vent the cooled air.
    """

    cost_relevance = CostRelevance.FREE_OF_COST
    MODELS_NO_DEVICE: ClassVar[bool] = True

    # Inputs
    TemperatureIndoorAir: ClassVar[str] = "TemperatureIndoorAir"
    TemperatureIndoorAirAtStartOfStepInCelsius: ClassVar[str] = "TemperatureIndoorAirAtStartOfStepInCelsius"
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
    #: float noise decides whether the windows open. The margin lies far above that noise and far above the
    #: simulator's convergence tolerance, and far below a temperature anyone would notice.
    WINDOW_OPENING_MARGIN_IN_KELVIN: ClassVar[float] = 0.01
    #: Dimensionless proportional gain on the normalized cooling error ``(T_air - T_aired) / (T_air - T_out)``.
    #: Estimate (owner decision 82, 2026-12-29): across TABULA archetypes and thermal-mass classes the building's
    #: normalized airing sensitivity ``|(dT_air/du) / (T_air - T_out)|`` is ~0.62 to 0.73, so ``0.25`` guarantees
    #: Picard contraction (< 0.2) within a step without carrying pass-to-pass solver state.
    PROPORTIONAL_GAIN: ClassVar[float] = 0.25
    #: Integral time constant of the opening bias, in s (15 min). Estimate (owner decision 82, 2026-12-29): scales
    #: the once-per-step anti-windup update by ``min(1, dt / INTEGRAL_TIME_IN_SECONDS)`` so fine (60 s) and coarse
    #: (900 s) runs agree on airing heat and overheating hours while keeping discrete-time stability at long steps.
    INTEGRAL_TIME_IN_SECONDS: ClassVar[float] = 900.0
    #: Opening share below which nearly shut windows snap closed. Numerical threshold (owner decision 82, 2026-12-29;
    #: matches :attr:`hisim.subcomponents.pi_thermostat.PiThermostatValve.CLOSED_THRESHOLD`).
    CLOSED_THRESHOLD: ClassVar[float] = 1e-5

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

        self.indoor_air_temperature_channel = temperature_input(self.TemperatureIndoorAir)
        self.indoor_air_temperature_at_start_of_step_channel = temperature_input(self.TemperatureIndoorAirAtStartOfStepInCelsius)
        self.outside_temperature_channel = temperature_input(self.TemperatureOutside)
        self.effective_set_heating_temperature_channel = temperature_input(self.EffectiveSetHeatingTemperatureInCelsius)
        self.effective_set_cooling_temperature_channel = temperature_input(self.EffectiveSetCoolingTemperatureInCelsius)
        self.rooms_have_a_cooling_device_channel = self.add_input(
            self.component_name, self.RoomsHaveACoolingDevice, lt.LoadTypes.ANY, lt.Units.BINARY, True
        )
        self.heating_season_channel = self.add_input(
            self.component_name, self.HeatingSeason, lt.LoadTypes.ANY, lt.Units.BINARY, True
        )
        self.window_open_share_of_step_channel = self.add_output(
            self.component_name,
            self.WindowOpenShareOfStep,
            lt.LoadTypes.ANY,
            lt.Units.FRACTION,
            output_description=(
                "The share of the step the windows are open, from 0 to 1: modulated toward the temperature the "
                "occupants air down to from current-step indoor and outdoor air temperatures, 1 when outside air "
                "cannot reach that target, and 0 when the windows are shut."
            ),
        )
        self.open_window_channel = self.add_output(
            self.component_name,
            self.OpenWindow,
            lt.LoadTypes.ANY,
            lt.Units.BINARY,
            output_description="1 in a step in which the occupants have the windows open, else 0.",
        )
        self.add_default_connections(self.get_default_connections_from_building())
        self.add_default_connections(self.get_default_connections_from_weather())
        self.add_default_connections(self.get_default_connections_from_room_thermostat())
        self.add_default_connections(self.get_default_connections_from_heating_curve())

    @classmethod
    def get_default_connections_from_building(cls) -> List[ComponentConnection]:
        """Return the connections of the room's air temperatures and of whether a device can cool it."""
        return [
            ComponentConnection(name, "Building", name)
            for name in (
                cls.TemperatureIndoorAir,
                cls.TemperatureIndoorAirAtStartOfStepInCelsius,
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
        """Return whether the occupants allow the windows to be open in this step.

        They open them when the room is more than :attr:`WINDOW_OPENING_MARGIN_IN_KELVIN` above the cooling set
        temperature and above the temperature they air down to. Once open, the windows may stay open below it too, as
        long as the previous step left them open. Open or not, they stay shut on a day a device may cool and when the
        outside is not cooler than the room.
        For example, with a 22 °C closing temperature, a 25 °C cooling set temperature and 18 °C outside, the windows
        open at 25.5 °C, may stay open at 22 °C and do not open at 24 °C. With a 20 °C cooling set temperature they open
        above 22.01 °C.

        Every argument is fixed when the step starts or is a signal, so the room's own reaction to heating or airing
        cannot flip this gate between passes.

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
                or max(set_cooling_temperature_in_celsius, aired_temperature_in_celsius)
                < indoor_air_temperature_in_celsius - cls.WINDOW_OPENING_MARGIN_IN_KELVIN
            )
        )

    @classmethod
    def window_opening_step(
        cls,
        *,
        indoor_air_temperature_in_celsius: float,
        outside_temperature_in_celsius: float,
        aired_temperature_in_celsius: float,
        integral_bias_at_step_start: float,
        seconds_per_timestep: int,
    ) -> Tuple[float, float]:
        """Return ``(open_share_of_step, next_integral_bias)`` from current-step indoor and outdoor air temperatures.

        Drives the opening share with a proportional-integral law on the normalized cooling error
        ``(T_air - T_aired) / (T_air - T_out)``:

        * When the outside is not cooler than the current indoor air, the share is 0 so open windows never heat the room.
        * When the outside is cooler than the room but at or above ``aired_temperature_in_celsius``, even fully open
          windows cannot cool past the target, so the share is 1 and anti-windup holds ``integral_bias_at_step_start``.
        * Otherwise the proportional term adjusts smoothly around ``integral_bias_at_step_start`` and the integral
          updates once per step with anti-windup, scaled by ``min(1, dt / INTEGRAL_TIME_IN_SECONDS)``.

        Non-finite room, outside, target, or bias values propagate ``NaN`` rather than clamping to 0 so the caller
        rejects the faulty step.

        Args:
            indoor_air_temperature_in_celsius: Current-pass indoor air temperature, in °C.
            outside_temperature_in_celsius: Outside air temperature, in °C.
            aired_temperature_in_celsius: Target indoor air temperature the occupants air down to, in °C.
            integral_bias_at_step_start: Integral opening bias committed at the end of the previous step, in ``[0, 1]``.
            seconds_per_timestep: Length of one simulation step, in s.

        Returns:
            ``(open_share_of_step, next_integral_bias)``, each in ``[0, 1]`` (or ``NaN`` for non-finite inputs).
        """
        if not (
            -math.inf < indoor_air_temperature_in_celsius < math.inf
            and -math.inf < outside_temperature_in_celsius < math.inf
            and -math.inf < aired_temperature_in_celsius < math.inf
            and -math.inf < integral_bias_at_step_start < math.inf
        ):
            return math.nan, math.nan
        if indoor_air_temperature_in_celsius <= outside_temperature_in_celsius:
            return 0.0, 0.0
        if outside_temperature_in_celsius >= aired_temperature_in_celsius:
            return 1.0, integral_bias_at_step_start
        normalized_error = (indoor_air_temperature_in_celsius - aired_temperature_in_celsius) / (
            indoor_air_temperature_in_celsius - outside_temperature_in_celsius
        )
        share = integral_bias_at_step_start + cls.PROPORTIONAL_GAIN * normalized_error
        if share < cls.CLOSED_THRESHOLD:
            share = 0.0
        elif share > 1.0:
            share = 1.0
        if share == 0.0:
            return 0.0, 0.0
        if share >= 1.0 and normalized_error > 0.0:
            return share, integral_bias_at_step_start
        integral_step = min(1.0, seconds_per_timestep / cls.INTEGRAL_TIME_IN_SECONDS) * normalized_error
        next_integral = integral_bias_at_step_start + integral_step
        if next_integral < 0.0:
            next_integral = 0.0
        elif next_integral > 1.0:
            next_integral = 1.0
        return share, next_integral

    def initial_state(self) -> WindowControllerState:
        """Return shut windows in a house that has not been heated yet."""
        return WindowControllerState()

    def decide(self, *, timestep: int, stsv: SingleTimeStepValues, state: WindowControllerState) -> WindowControllerState:
        """Return whether and for how much of the step the windows are open, from current-step physical states.

        Args:
            timestep: The step.
            stsv: The values of the pass.
            state: The state at the end of the step before.

        Raises:
            ValueError: If any input read from ``stsv`` is not finite.
        """
        heating_season_value = stsv.get_input_value(self.heating_season_channel)
        rooms_have_a_cooling_device_value = stsv.get_input_value(self.rooms_have_a_cooling_device_channel)
        outside_temperature_in_celsius = stsv.get_input_value(self.outside_temperature_channel)
        set_heating_temperature_in_celsius = stsv.get_input_value(self.effective_set_heating_temperature_channel)
        set_cooling_temperature_in_celsius = stsv.get_input_value(self.effective_set_cooling_temperature_channel)
        indoor_air_temperature_at_start_of_step_in_celsius = stsv.get_input_value(
            self.indoor_air_temperature_at_start_of_step_channel
        )
        indoor_air_temperature_in_celsius = stsv.get_input_value(self.indoor_air_temperature_channel)
        if not (
            -math.inf < heating_season_value < math.inf
            and -math.inf < rooms_have_a_cooling_device_value < math.inf
            and -math.inf < outside_temperature_in_celsius < math.inf
            and -math.inf < set_heating_temperature_in_celsius < math.inf
            and -math.inf < set_cooling_temperature_in_celsius < math.inf
            and -math.inf < indoor_air_temperature_at_start_of_step_in_celsius < math.inf
            and -math.inf < indoor_air_temperature_in_celsius < math.inf
        ):
            raise ValueError(
                f"The window controller {self.component_name!r} received a non-finite input at step {timestep}: "
                f"indoor={indoor_air_temperature_in_celsius!r}, start_indoor={indoor_air_temperature_at_start_of_step_in_celsius!r}, "
                f"outside={outside_temperature_in_celsius!r}, set_heat={set_heating_temperature_in_celsius!r}, "
                f"set_cool={set_cooling_temperature_in_celsius!r}, season={heating_season_value!r}, "
                f"has_cooling={rooms_have_a_cooling_device_value!r}."
            )
        is_heating_season = heating_season_value > 0.5
        warmest_heating_set_temperature_in_celsius = self.warmest_heating_set_temperature_in_celsius(
            is_heating_season=is_heating_season,
            set_heating_temperature_in_celsius=set_heating_temperature_in_celsius,
            warmest_before_in_celsius=state.warmest_heating_set_temperature_in_celsius,
        )
        aired_temperature_in_celsius = self.config.aired_temperature_in_celsius(warmest_heating_set_temperature_in_celsius)
        windows_may_open = self.occupants_have_the_windows_open(
            windows_were_open=state.windows_are_open,
            a_device_may_cool=not is_heating_season and rooms_have_a_cooling_device_value > 0.5,
            aired_temperature_in_celsius=aired_temperature_in_celsius,
            set_cooling_temperature_in_celsius=set_cooling_temperature_in_celsius,
            indoor_air_temperature_in_celsius=indoor_air_temperature_at_start_of_step_in_celsius,
            outside_temperature_in_celsius=outside_temperature_in_celsius,
        )
        if not windows_may_open:
            return WindowControllerState(
                open_share_of_step=0.0,
                integral_bias=0.0,
                warmest_heating_set_temperature_in_celsius=warmest_heating_set_temperature_in_celsius,
            )
        open_share_of_step, next_integral_bias = self.window_opening_step(
            indoor_air_temperature_in_celsius=indoor_air_temperature_in_celsius,
            outside_temperature_in_celsius=outside_temperature_in_celsius,
            aired_temperature_in_celsius=aired_temperature_in_celsius,
            integral_bias_at_step_start=state.integral_bias,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
        )
        return WindowControllerState(
            open_share_of_step=open_share_of_step,
            integral_bias=next_integral_bias,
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
