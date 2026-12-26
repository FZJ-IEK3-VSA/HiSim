"""The typed values one step of the heat pump passes between its functions.

:class:`HeatPumpOperation` and its companions (:class:`SpaceHeatingPowerRange`, :class:`HeatPumpStepConditions`,
:class:`HeatPumpMode`, :class:`OperatingTrack`, :class:`HeatPumpSwitchCounters`,
:class:`HeatPumpEnergyTotals`) carry one step's inputs, operating tracks, counters and running totals, so the
component's step is a chain of pure functions over them. Nothing here needs the component
(:mod:`hisim.components.more_advanced_heat_pump.heat_pump`).
"""

from dataclasses import dataclass
from enum import Enum
from typing import NamedTuple, Optional, assert_never

from hisim.components.more_advanced_heat_pump.backup_rod import RodAssistedHeating


class SpaceHeatingPowerRange(NamedTuple):
    """The space-heating electricity the heat pump's compressor would draw at full load and at its minimum load, in W.

    The heat pump publishes both once per step, from the step's start temperatures, for its space-heating controller
    and the energy manager. Both are the compressor's: the backup heating rod is not part of them. For example, a
    compressor that gives 6,000 W of heat at a COP of 4 with a 1,800 W minimum thermal power has a range of 1,500 W at
    full load and 450 W at minimum load.
    """

    #: The compressor's electricity at full load, in W.
    full_load_electrical_power_in_watt: float
    #: The compressor's electricity at the minimum thermal power, in W; at most the full-load electricity.
    minimum_load_electrical_power_in_watt: float


@dataclass(frozen=True)
class HeatPumpStepConditions:

    """The temperatures the heat pump reads in one step.

    The hot-water set temperature is None without hot-water preparation.
    """

    #: The source temperature on the primary side, in °C.
    source_temperature_in_celsius: float
    #: The outside air temperature, in °C.
    ambient_temperature_in_celsius: float
    #: The return temperature of the space-heating circuit, in °C.
    space_heating_return_temperature_in_celsius: float
    #: The return temperature of the hot-water circuit, the tank's step mean, in °C; 0 without hot water.
    hot_water_return_temperature_in_celsius: float
    #: The space-heating set point, the outlet the machine holds while it heats the building, in °C: the raised
    #: outlet the controller asks for.
    space_heating_set_temperature_in_celsius: float
    #: The hot-water supply temperature the hot-water controller aims at, in °C, or None without hot water: the
    #: raised outlet the controller asks for.
    hot_water_supply_set_temperature_in_celsius: Optional[float]
    #: The lowest temperature a cooling circuit may be supplied at, in °C: the heating curve's condensation floor,
    #: which the space-heating controller forwards.
    minimal_cooling_supply_temperature_in_celsius: float
    #: The space-heating outlet the controller would hold without the energy manager's raise, in °C.
    space_heating_set_temperature_without_raise_in_celsius: float
    #: The hot-water supply temperature without the raise, in °C, or None without hot water.
    hot_water_supply_set_temperature_without_raise_in_celsius: Optional[float]
    #: The instantaneous outdoor air temperature the air-source machine's defrost reads, in °C; 0 in a test that
    #: steps the component without a weather source.
    temperature_outside_in_celsius: float = 0.0
    #: The outdoor relative humidity the air-source machine's defrost reads, in %; 0 in a test that steps the
    #: component without a weather source, which is dry air and so has no defrost.
    relative_humidity_in_percent: float = 0.0
    #: The station pressure at which the humidity ratio of the outdoor air is computed, in Pa; 0 in a test without a
    #: weather source. A positive humidity at a pressure of 0 is refused by the defrost law.
    pressure_in_pascal: float = 0.0
    #: Start-of-step and end-of-step DHW tank temperatures, in °C, when wired (for coarse-step trajectory COP).
    hot_water_tank_start_temperature_in_celsius: Optional[float] = None
    hot_water_tank_end_temperature_in_celsius: Optional[float] = None
    #: The buffer temperature passive cooling aims at, in °C: the space-heating controller's cooling target, or None
    #: when the cooling-target channel is disconnected (passive cooling then falls back to the space-heating set point).
    cooling_target_temperature_in_celsius: Optional[float] = None
    #: Whether the space-heating L1 controller released the backup heating rod to cover a sustained capacity shortfall.
    backup_rod_released: bool = False
    #: Optional emitter return temperature entering the space-heating buffer, in °C, when wired.
    emitter_return_temperature_in_celsius: Optional[float] = None

    def validate_air_source_temperatures(self, is_air_source: bool) -> "HeatPumpStepConditions":
        """Ensure an air-source machine's source, ambient and defrost temperatures all read the same hourly air.

        Args:
            is_air_source: Whether this machine draws from outdoor air (defrosts).

        Returns:
            ``self``, unchanged, so callers can chain validation at construction.

        Raises:
            ValueError: If an air-source machine's three outdoor air inputs disagree (or are NaN).
        """
        if is_air_source and not (
            self.source_temperature_in_celsius
            == self.ambient_temperature_in_celsius
            == self.temperature_outside_in_celsius
        ):
            raise ValueError(
                "The air-source heat pump's source, ambient and defrost temperatures must all be the same hourly "
                f"outdoor air, got TemperatureInputPrimary={self.source_temperature_in_celsius!r} °C, "
                f"TemperatureAmbient={self.ambient_temperature_in_celsius!r} °C and "
                f"TemperatureOutsideInCelsius={self.temperature_outside_in_celsius!r} °C."
            )
        return self


class HeatPumpMode(int, Enum):
    """The operating modes of the heat pump, carrying the ``State`` signal values it reads and publishes.

    The space-heating controller sends ``1`` (space heating), ``-1`` (cooling) or ``0`` (off); the hot-water
    controller sends ``2`` (domestic hot water) or ``0`` (off). The heat pump publishes the same integer values on
    ``State``.
    """

    #: Cooling the building through the space-heating circuit.
    COOLING = -1
    #: Off: neither heating nor cooling.
    OFF = 0
    #: Heating the building through the space-heating circuit.
    SPACE_HEATING = 1
    #: Heating the domestic hot-water tank.
    DHW = 2

    @classmethod
    def from_signal(cls, signal: float) -> "HeatPumpMode":
        """Return the :class:`HeatPumpMode` matching a controller or port signal value.

        Args:
            signal: Numeric mode signal (``1`` space heating, ``2`` DHW, ``-1`` cooling, ``0`` off).

        Returns:
            The matching :class:`HeatPumpMode` member.

        Raises:
            ValueError: If ``signal`` is a boolean or not one of ``-1``, ``0``, ``1`` or ``2``.
        """
        if isinstance(signal, cls):
            return signal
        if isinstance(signal, bool):
            raise ValueError(
                f"Unknown mode for Advanced HPLib On_Off: {signal!r}. "
                "Expected -1 (cooling), 0 (off), 1 (space heating) or 2 (DHW)."
            )
        if signal == 0:
            return cls.OFF
        if signal == 1:
            return cls.SPACE_HEATING
        if signal == 2:
            return cls.DHW
        if signal == -1:
            return cls.COOLING
        raise ValueError(
            f"Unknown mode for Advanced HPLib On_Off: {signal!r}. "
            "Expected -1 (cooling), 0 (off), 1 (space heating) or 2 (DHW)."
        )

    @property
    def is_heating(self) -> bool:
        """Return whether this mode heats (space heating or domestic hot water)."""
        return self is HeatPumpMode.SPACE_HEATING or self is HeatPumpMode.DHW


class OperatingTrack(NamedTuple):
    """One operating-mode track of the heat pump: the active mode and elapsed time in that regime, in s.

    Replaces four coupled primitive fields (heating, cooling and off timers plus the previous numeric mode) with a
    single immutable value object so mutually exclusive timers can never be non-zero together and mode/timer state
    can never desynchronise. Space heating (:attr:`HeatPumpMode.SPACE_HEATING`) and domestic hot water
    (:attr:`HeatPumpMode.DHW`) share the heating regime timer: switching between them carries
    ``elapsed_time_in_seconds`` forward instead of resetting it.

    The heat pump carries two tracks: the control track (the mode after minimum running and idle times, feeding
    minimum times and the start-up ramp) and the published track (what the machine ran, where a space-heating or
    cooling step at a part-load ratio of 0 is :attr:`HeatPumpMode.OFF`). For example, at 900 s a space-heating step
    at ratio 0 after 600 s of heating yields ``OperatingTrack(HeatPumpMode.SPACE_HEATING, 1500)`` on the control
    track and ``OperatingTrack(HeatPumpMode.OFF, 900)`` on the published track.

    Built as a ``NamedTuple`` rather than a frozen dataclass to keep per-pass ``i_simulate`` allocations lightweight.
    """

    #: Operating mode of this track.
    mode: HeatPumpMode = HeatPumpMode.OFF
    #: Cumulative time spent in the current regime (heating, cooling or off), in s (non-negative).
    elapsed_time_in_seconds: int = 0

    @classmethod
    def idle(cls, elapsed_time_in_seconds: int = 0) -> "OperatingTrack":
        """Return an :attr:`HeatPumpMode.OFF` track that has been idle for ``elapsed_time_in_seconds``, in s.

        Args:
            elapsed_time_in_seconds: Cumulative idle duration, in s (0 or more).

        Returns:
            An idle :class:`OperatingTrack`.

        Raises:
            ValueError: If ``elapsed_time_in_seconds`` is a boolean or negative.
        """
        if isinstance(elapsed_time_in_seconds, bool) or elapsed_time_in_seconds < 0:
            raise ValueError(
                f"OperatingTrack elapsed_time_in_seconds must be a non-negative int, got {elapsed_time_in_seconds!r} s."
            )
        return cls(mode=HeatPumpMode.OFF, elapsed_time_in_seconds=elapsed_time_in_seconds)

    @property
    def time_on_heating_in_seconds(self) -> int:
        """Return how long this track has been heating (space heating or DHW), in s; 0 while cooling or off."""
        match self.mode:
            case HeatPumpMode.SPACE_HEATING | HeatPumpMode.DHW:
                return self.elapsed_time_in_seconds
            case HeatPumpMode.COOLING | HeatPumpMode.OFF:
                return 0
            case _:
                assert_never(self.mode)

    @property
    def time_on_cooling_in_seconds(self) -> int:
        """Return how long this track has been cooling, in s; 0 while heating or off."""
        match self.mode:
            case HeatPumpMode.COOLING:
                return self.elapsed_time_in_seconds
            case HeatPumpMode.SPACE_HEATING | HeatPumpMode.DHW | HeatPumpMode.OFF:
                return 0
            case _:
                assert_never(self.mode)

    @property
    def time_off_in_seconds(self) -> int:
        """Return how long this track has been off, in s; 0 while heating or cooling."""
        match self.mode:
            case HeatPumpMode.OFF:
                return self.elapsed_time_in_seconds
            case HeatPumpMode.SPACE_HEATING | HeatPumpMode.DHW | HeatPumpMode.COOLING:
                return 0
            case _:
                assert_never(self.mode)

    def apply_minimum_times(
        self,
        *,
        requested_mode: HeatPumpMode,
        minimum_running_time_in_seconds: float,
        minimum_idle_time_in_seconds: float,
    ) -> HeatPumpMode:
        """Return the effective operating mode after enforcing minimum running and idle times in cycling mode.

        While heating (:attr:`HeatPumpMode.SPACE_HEATING` or :attr:`HeatPumpMode.DHW`) below
        ``minimum_running_time_in_seconds``, only a stop request (:attr:`HeatPumpMode.OFF`) is held in the current
        heating mode: switching between space heating and DHW is allowed while the compressor keeps running (and any
        other non-off request passes through, preserving the historical heating-vs-cooling asymmetry). While
        :attr:`HeatPumpMode.COOLING` below ``minimum_running_time_in_seconds``, every requested mode is held in
        :attr:`HeatPumpMode.COOLING`. While :attr:`HeatPumpMode.OFF` below ``minimum_idle_time_in_seconds``, every
        requested mode is held in :attr:`HeatPumpMode.OFF`.

        For example, a machine that has heated space for 540 s with a 600 s minimum running time stays in
        :attr:`HeatPumpMode.SPACE_HEATING` when asked for :attr:`HeatPumpMode.OFF`, but stops at 600 s.

        Args:
            requested_mode: Mode requested by the controllers for this step.
            minimum_running_time_in_seconds: Minimum continuous running time before stopping, in s (0 or more).
            minimum_idle_time_in_seconds: Minimum continuous idle time before starting, in s (0 or more).

        Returns:
            The effective :class:`HeatPumpMode` the machine runs on in this step.

        Raises:
            ValueError: If ``elapsed_time_in_seconds`` or either minimum time is negative, NaN, or boolean.
        """
        if isinstance(self.elapsed_time_in_seconds, bool) or self.elapsed_time_in_seconds < 0:
            raise ValueError(
                f"OperatingTrack elapsed_time_in_seconds must be a non-negative int, got {self.elapsed_time_in_seconds!r} s."
            )
        if isinstance(minimum_running_time_in_seconds, bool) or not minimum_running_time_in_seconds >= 0.0:
            raise ValueError(
                f"Minimum running time must be a non-negative finite duration, got {minimum_running_time_in_seconds!r} s."
            )
        if isinstance(minimum_idle_time_in_seconds, bool) or not minimum_idle_time_in_seconds >= 0.0:
            raise ValueError(
                f"Minimum idle time must be a non-negative finite duration, got {minimum_idle_time_in_seconds!r} s."
            )
        match self.mode:
            case HeatPumpMode.SPACE_HEATING | HeatPumpMode.DHW:
                if self.elapsed_time_in_seconds < minimum_running_time_in_seconds and requested_mode is HeatPumpMode.OFF:
                    return self.mode
                return requested_mode
            case HeatPumpMode.COOLING:
                if self.elapsed_time_in_seconds < minimum_running_time_in_seconds:
                    return HeatPumpMode.COOLING
                return requested_mode
            case HeatPumpMode.OFF:
                if self.elapsed_time_in_seconds < minimum_idle_time_in_seconds:
                    return HeatPumpMode.OFF
                return requested_mode
            case _:
                assert_never(self.mode)

    def advance(self, *, next_mode: HeatPumpMode, seconds_per_timestep: int) -> "OperatingTrack":
        """Return the track after running one step of ``seconds_per_timestep`` in ``next_mode``.

        Staying within the same operating regime adds ``seconds_per_timestep`` to ``elapsed_time_in_seconds``;
        switching to a different regime resets the timer to ``seconds_per_timestep``. Space heating and domestic
        hot water share the heating regime, so switching between :attr:`HeatPumpMode.SPACE_HEATING` and
        :attr:`HeatPumpMode.DHW` continues accumulating the heating timer.

        For example, ``OperatingTrack(HeatPumpMode.SPACE_HEATING, 600).advance(next_mode=HeatPumpMode.DHW,
        seconds_per_timestep=60)`` returns ``OperatingTrack(HeatPumpMode.DHW, 660)``.

        Args:
            next_mode: Operating mode active during this step.
            seconds_per_timestep: Length of the step, in s (strictly positive integer).

        Returns:
            The updated :class:`OperatingTrack` at the end of the step.

        Raises:
            ValueError: If ``elapsed_time_in_seconds`` is negative or ``seconds_per_timestep`` is not a positive int.
        """
        if isinstance(self.elapsed_time_in_seconds, bool) or self.elapsed_time_in_seconds < 0:
            raise ValueError(
                f"OperatingTrack elapsed_time_in_seconds must be a non-negative int, got {self.elapsed_time_in_seconds!r} s."
            )
        if isinstance(seconds_per_timestep, bool) or seconds_per_timestep <= 0:
            raise ValueError(
                f"Step length seconds_per_timestep must be a positive int, got {seconds_per_timestep!r} s."
            )
        match next_mode:
            case HeatPumpMode.SPACE_HEATING | HeatPumpMode.DHW:
                elapsed_before = self.time_on_heating_in_seconds
            case HeatPumpMode.COOLING:
                elapsed_before = self.time_on_cooling_in_seconds
            case HeatPumpMode.OFF:
                elapsed_before = self.time_off_in_seconds
            case _:
                assert_never(next_mode)
        return OperatingTrack(mode=next_mode, elapsed_time_in_seconds=elapsed_before + seconds_per_timestep)


@dataclass(frozen=True)
class HeatPumpSwitchCounters:

    """How often the heat pump has entered space heating, hot water and operation, since the run began.

    Each count is a number of switches, dimensionless.
    """

    #: Switches into space heating.
    space_heating: int
    #: Switches into hot water.
    hot_water: int
    #: Switches from off into any mode.
    on_off: int

    @classmethod
    def after_step(
        cls,
        *,
        on_off: float,
        control_on_off: float,
        published_previous: float,
        control_previous: float,
        space_heating_count: int,
        hot_water_count: int,
        on_off_count: int,
        commanded_starts: int,
        hot_water_switch_over_starts: int = 0,
    ) -> "HeatPumpSwitchCounters":
        """Return the updated switch counters after one step on the published track.

        Args:
            on_off: Published mode of this step (1 space heating, 2 hot water, -1 cooling, 0 off).
            control_on_off: Control mode of this step, after minimum times.
            published_previous: Published mode of the step before.
            control_previous: Control mode of the step before.
            space_heating_count: Running ``CounterSwitchToSH`` before this step.
            hot_water_count: Running ``CounterSwitchToDHW`` before this step.
            on_off_count: Running ``CounterOnOff`` before this step.
            commanded_starts: Whole space-heating cycling starts commanded by the SH controller, 0 or more.
            hot_water_switch_over_starts: Whole coarse-step hot-water switch-over starts after a cycling SH step, 0 or
                more; added only to ``on_off`` (not a second ``hot_water`` switch or ``space_heating`` switch).

        Returns:
            The counters after the step.

        Raises:
            ValueError: If ``commanded_starts`` or ``hot_water_switch_over_starts`` is negative.
        """
        if commanded_starts < 0:
            raise ValueError(f"The space-heating controller commands 0 or more compressor starts, got {commanded_starts!r}.")
        if hot_water_switch_over_starts < 0:
            raise ValueError(
                f"Hot-water switch-over estimates 0 or more compressor starts, got {hot_water_switch_over_starts!r}."
            )
        resumes_space_heating = control_previous == 1 and control_on_off == 1
        return cls(
            space_heating=space_heating_count
            + (1 if published_previous != on_off and on_off == 1 and not resumes_space_heating else 0)
            + commanded_starts,
            hot_water=hot_water_count + (1 if published_previous != on_off and on_off == 2 else 0),
            on_off=on_off_count
            + (1 if published_previous == 0 and on_off != 0 and not resumes_space_heating else 0)
            + commanded_starts
            + hot_water_switch_over_starts,
        )


@dataclass(frozen=True)
class HeatPumpOperation:

    """The heat pump's powers, outlets and flows in one step, whatever mode it runs in.

    Each mode fills it through one factory (:meth:`space_heating`, :meth:`hot_water`, :meth:`cooling`,
    :meth:`idle`); the circuit that does not run has no flow and its outlet is its return. The totals are
    properties, summed in one order, so every output derives from the same numbers. A heating circuit's heat is the
    compressor's and the backup heating rod's (:class:`RodAssistedHeating`); its electricity for space heating or hot
    water is the compressor's, and the rod's electricity is its own field.
    """

    #: The heat the space-heating circuit carries, in W; negative while cooling.
    thermal_power_space_heating_in_watt: float
    #: The heat the hot-water circuit carries, in W.
    thermal_power_hot_water_in_watt: float
    #: The compressor's electricity for space heating, in W.
    electrical_power_space_heating_in_watt: float
    #: The compressor's electricity for hot water, in W.
    electrical_power_hot_water_in_watt: float
    #: The compressor's electricity for active cooling, in W.
    electrical_power_cooling_in_watt: float
    #: The brine or well pump's electricity, in W.
    electrical_power_brine_pump_in_watt: float
    #: The backup heating rod's electricity, in W, in space heating or hot water; also its heat.
    electrical_power_heating_rod_in_watt: float
    #: The coefficient of performance of heating, the circuit's heat over the compressor's and the rod's
    #: electricity, dimensionless; 0 while not heating.
    cop: float
    #: The energy efficiency ratio of cooling, dimensionless.
    eer: float
    #: The space-heating circuit's outlet temperature, in °C.
    outlet_temperature_space_heating_in_celsius: float
    #: The hot-water circuit's outlet temperature, in °C.
    outlet_temperature_hot_water_in_celsius: float
    #: The space-heating circuit's mass flow, in kg/s.
    mass_flow_space_heating_in_kg_per_second: float
    #: The hot-water circuit's mass flow, in kg/s.
    mass_flow_hot_water_in_kg_per_second: float
    #: Whether the step runs in a cooling mode, active or passive. The mode decides, not the sign of the
    #: space-heating heat: a reverse-cycle defrost draws heat out of the circuit in a heating mode.
    cools: bool
    #: Heat the reverse cycle rejects outdoors to melt the ice, in W; 0 without defrosting. Its own ambient-heat
    #: loss port books it, so the step's three ambient parts stay the non-defrost exchange.
    defrost_heat_to_ambient_in_watt: float
    #: Optional brine-pump electricity attributed to cooling in a coarse step that runs both hot water and cooling,
    #: in W; ``None`` for a single-mode step (where cooling owns the whole brine-pump draw while ``cools`` is True).
    electrical_power_brine_pump_for_cooling_in_watt: Optional[float] = None
    #: Fraction of the step the compressor actually runs, in ``[0, 1]`` (1 for continuous running, cycling or
    #: part-load share below it, 0 when the compressor is off or in passive cooling).
    compressor_running_share: float = 0.0

    @property
    def brine_pump_electrical_power_for_cooling_in_watt(self) -> float:
        """Return the share of the brine pump's electricity attributable to cooling, in W, >= 0."""
        if self.electrical_power_brine_pump_for_cooling_in_watt is not None:
            return self.electrical_power_brine_pump_for_cooling_in_watt
        return self.electrical_power_brine_pump_in_watt if self.cools else 0.0

    @property
    def is_combined_hot_water_and_cooling(self) -> bool:
        """Return whether this coarse step ran both a hot-water charge and a cooling charge sequentially."""
        return self.cools and self.thermal_power_hot_water_in_watt > 0.0

    @property
    def _hot_water_ambient_exchange_in_watt(self) -> float:
        """Return the hot-water share's net ambient heat exchange in a combined hot-water and cooling step, in W."""
        hot_water_brine_pump_in_watt = (
            self.electrical_power_brine_pump_in_watt - self.brine_pump_electrical_power_for_cooling_in_watt
        )
        return (
            self.thermal_power_hot_water_in_watt
            - self.electrical_power_hot_water_in_watt
            - self.electrical_power_heating_rod_in_watt
            - hot_water_brine_pump_in_watt
            + self.defrost_heat_to_ambient_in_watt
        )

    @property
    def total_thermal_power_in_watt(self) -> float:
        """Return the heat of both circuits, in W."""
        return self.thermal_power_hot_water_in_watt + self.thermal_power_space_heating_in_watt

    @property
    def compressor_electrical_power_in_watt(self) -> float:
        """Return the compressor's electricity in every mode, without the backup heating rod and the brine pump, in W.

        A start owes its start-up loss only in a step where this is above 0, and a step books that loss only up to
        the compressor's full load less this draw: passive cooling runs only the brine pump, so a step that enters
        it is no compressor start. For example, a space-heating step drawing 1,200 W in
        the compressor and 300 W in the rod gives 1,200 W.
        """
        return (
            self.electrical_power_hot_water_in_watt
            + self.electrical_power_space_heating_in_watt
            + self.electrical_power_cooling_in_watt
        )

    @property
    def total_electrical_power_in_watt(self) -> float:
        """Return the electricity of the compressor in every mode, of the backup heating rod and of the brine pump, in W."""
        return (
            self.electrical_power_hot_water_in_watt
            + self.electrical_power_space_heating_in_watt
            + self.electrical_power_cooling_in_watt
            + self.electrical_power_brine_pump_in_watt
            + self.electrical_power_heating_rod_in_watt
        )

    @property
    def thermal_power_from_environment_in_watt(self) -> float:
        """Return the heat taken from the source, the heat delivered minus the electricity, in W.

        Signed: negative while the machine cools (it rejects the heat it draws plus its electricity) and in a step that
        heats at a coefficient of performance below 1, which the SCOP calibration on top of the Carnot-efficiency COP
        can give. The energy balance reads its three parts, :attr:`heat_from_ambient_in_watt`,
        :attr:`heat_to_ambient_in_watt` and :attr:`electricity_lost_in_watt`, whose difference it is. A defrost step's
        rejected heat is booked on :attr:`defrost_heat_to_ambient_in_watt` instead and added back here, so the three
        parts and that fourth port together close the step.
        """
        return (
            self.total_thermal_power_in_watt
            - self.total_electrical_power_in_watt
            + self.defrost_heat_to_ambient_in_watt
        )

    @property
    def heat_from_ambient_in_watt(self) -> float:
        """Return the heat the machine takes from its source in a step that heats, in W, >= 0.

        For example, 8,000 W of heat delivered for 2,000 W of electricity take 6,000 W from the outside air. Zero in a
        pure cooling step, and in a step whose electricity exceeds its heat (:attr:`electricity_lost_in_watt`). In a
        coarse step that charges hot water and cools sequentially (:meth:`hot_water_and_cooling`), returns the hot-water
        share's intake from the source. In a step with a reverse-cycle defrost the heat that cycle draws from the water
        and rejects outdoors is booked on :attr:`defrost_heat_to_ambient_in_watt` and added back in
        :attr:`thermal_power_from_environment_in_watt`, so this is the intake of the heating share alone.
        """
        if self.is_combined_hot_water_and_cooling:
            return max(self._hot_water_ambient_exchange_in_watt, 0.0)
        if self.cools:
            return 0.0
        return max(self.thermal_power_from_environment_in_watt, 0.0)

    @property
    def heat_to_ambient_in_watt(self) -> float:
        """Return the heat the machine rejects to its source while it cools, in W, >= 0: the heat it draws plus its electricity.

        For example, drawing 6,000 W from the space-heating circuit with 2,000 W of compressor electricity rejects
        8,000 W; passive cooling rejects the drawn heat plus the brine pump's electricity. Zero in a step that does not
        cool. In a combined hot-water and cooling coarse step (:meth:`hot_water_and_cooling`), returns the cooling
        share's rejection to the sink.
        """
        if not self.cools:
            return 0.0
        if self.is_combined_hot_water_and_cooling:
            cooling_exchange_in_watt = (
                self.thermal_power_space_heating_in_watt
                - self.electrical_power_cooling_in_watt
                - self.brine_pump_electrical_power_for_cooling_in_watt
            )
            return max(-cooling_exchange_in_watt, 0.0)
        return max(-self.thermal_power_from_environment_in_watt, 0.0)

    @property
    def electricity_lost_in_watt(self) -> float:
        """Return the electricity beyond the heat delivered in a heating share, in W, >= 0.

        At a calibrated coefficient of performance below 1 the machine draws more electricity than it delivers as
        heat: 4,000 W for 3,520 W of heat at a COP of 0.88 lose 480 W. That is no heat taken from the source and no
        heat rejected while cooling, so it is booked as a loss. Zero in a pure cooling step.
        """
        if self.is_combined_hot_water_and_cooling:
            return max(-self._hot_water_ambient_exchange_in_watt, 0.0)
        if self.cools:
            return 0.0
        return max(-self.thermal_power_from_environment_in_watt, 0.0)

    @staticmethod
    def space_heating(
        conditions: HeatPumpStepConditions,
        *,
        heating: RodAssistedHeating,
        electrical_power_brine_pump_in_watt: float,
        eer: float,
    ) -> "HeatPumpOperation":
        """Return a step that heats the building; the hot-water circuit idles at its return.

        The brine pump is modelled as a fixed-speed circulation pump running at its rated power while the compressor
        runs, so it draws ``heating.compressor_running_share`` times its rated power: 100 % on a modulated step where
        the compressor runs continuously (not the output's capacity share), and the cycling fraction below the
        compressor's minimum output or on a part-loaded cycling step.
        """
        return HeatPumpOperation(
            thermal_power_space_heating_in_watt=heating.thermal_power_in_watt,
            thermal_power_hot_water_in_watt=0.0,
            electrical_power_space_heating_in_watt=heating.compressor_electrical_power_in_watt,
            electrical_power_hot_water_in_watt=0.0,
            electrical_power_cooling_in_watt=0.0,
            electrical_power_brine_pump_in_watt=heating.compressor_running_share * electrical_power_brine_pump_in_watt,
            electrical_power_heating_rod_in_watt=heating.heating_rod_electrical_power_in_watt,
            cop=heating.cop,
            eer=eer,
            outlet_temperature_space_heating_in_celsius=heating.outlet_temperature_in_celsius,
            outlet_temperature_hot_water_in_celsius=conditions.hot_water_return_temperature_in_celsius,
            mass_flow_space_heating_in_kg_per_second=heating.mass_flow_in_kg_per_second,
            mass_flow_hot_water_in_kg_per_second=0.0,
            cools=False,
            defrost_heat_to_ambient_in_watt=0.0,
            compressor_running_share=heating.compressor_running_share,
        )

    @staticmethod
    def hot_water(
        conditions: HeatPumpStepConditions,
        *,
        heating: RodAssistedHeating,
        electrical_power_brine_pump_in_watt: float,
        eer: float,
    ) -> "HeatPumpOperation":
        """Return a step that heats the hot water; the space-heating circuit idles at its return.

        The brine pump is modelled as a fixed-speed circulation pump running at its rated power while the compressor
        runs, so it draws ``heating.compressor_running_share`` times its rated power: 100 % on a full-step charge, and
        the part-load running fraction above the part-load threshold.
        """
        return HeatPumpOperation(
            thermal_power_space_heating_in_watt=0.0,
            thermal_power_hot_water_in_watt=heating.thermal_power_in_watt,
            electrical_power_space_heating_in_watt=0.0,
            electrical_power_hot_water_in_watt=heating.compressor_electrical_power_in_watt,
            electrical_power_cooling_in_watt=0.0,
            electrical_power_brine_pump_in_watt=heating.compressor_running_share * electrical_power_brine_pump_in_watt,
            electrical_power_heating_rod_in_watt=heating.heating_rod_electrical_power_in_watt,
            cop=heating.cop,
            eer=eer,
            outlet_temperature_space_heating_in_celsius=conditions.space_heating_return_temperature_in_celsius,
            outlet_temperature_hot_water_in_celsius=heating.outlet_temperature_in_celsius,
            mass_flow_space_heating_in_kg_per_second=0.0,
            mass_flow_hot_water_in_kg_per_second=heating.mass_flow_in_kg_per_second,
            cools=False,
            defrost_heat_to_ambient_in_watt=0.0,
            compressor_running_share=heating.compressor_running_share,
        )

    @staticmethod
    def cooling(
        conditions: HeatPumpStepConditions,
        *,
        thermal_power_in_watt: float,
        electrical_power_cooling_in_watt: float,
        electrical_power_brine_pump_in_watt: float,
        cop: float,
        eer: float,
        outlet_temperature_in_celsius: float,
        mass_flow_in_kg_per_second: float,
        compressor_running_share: float = 0.0,
    ) -> "HeatPumpOperation":
        """Return a step that cools the building through the space-heating circuit; the hot water idles."""
        return HeatPumpOperation(
            thermal_power_space_heating_in_watt=thermal_power_in_watt,
            thermal_power_hot_water_in_watt=0.0,
            electrical_power_space_heating_in_watt=0.0,
            electrical_power_hot_water_in_watt=0.0,
            electrical_power_cooling_in_watt=electrical_power_cooling_in_watt,
            electrical_power_brine_pump_in_watt=electrical_power_brine_pump_in_watt,
            electrical_power_heating_rod_in_watt=0.0,
            cop=cop,
            eer=eer,
            outlet_temperature_space_heating_in_celsius=outlet_temperature_in_celsius,
            outlet_temperature_hot_water_in_celsius=conditions.hot_water_return_temperature_in_celsius,
            mass_flow_space_heating_in_kg_per_second=mass_flow_in_kg_per_second,
            mass_flow_hot_water_in_kg_per_second=0.0,
            cools=True,
            defrost_heat_to_ambient_in_watt=0.0,
            compressor_running_share=compressor_running_share,
        )

    @staticmethod
    def hot_water_and_cooling(
        *, hot_water: "HeatPumpOperation", cooling: "HeatPumpOperation"
    ) -> "HeatPumpOperation":
        """Combine a hot-water charge and a cooling charge that ran sequentially in one coarse step.

        Above the part-load threshold a partial hot-water charge leaves the remainder of the step (``1 - r_dhw``) free
        for cooling; combining the two non-overlapping operations preserves exact energy balance on both loops and
        separates ambient intake (hot water), ambient rejection (cooling) and the cooling brine-pump share.
        """
        return HeatPumpOperation(
            thermal_power_space_heating_in_watt=cooling.thermal_power_space_heating_in_watt,
            thermal_power_hot_water_in_watt=hot_water.thermal_power_hot_water_in_watt,
            electrical_power_space_heating_in_watt=0.0,
            electrical_power_hot_water_in_watt=hot_water.electrical_power_hot_water_in_watt,
            electrical_power_cooling_in_watt=cooling.electrical_power_cooling_in_watt,
            electrical_power_brine_pump_in_watt=(
                hot_water.electrical_power_brine_pump_in_watt + cooling.electrical_power_brine_pump_in_watt
            ),
            electrical_power_heating_rod_in_watt=hot_water.electrical_power_heating_rod_in_watt,
            cop=hot_water.cop,
            eer=cooling.eer,
            outlet_temperature_space_heating_in_celsius=cooling.outlet_temperature_space_heating_in_celsius,
            outlet_temperature_hot_water_in_celsius=hot_water.outlet_temperature_hot_water_in_celsius,
            mass_flow_space_heating_in_kg_per_second=cooling.mass_flow_space_heating_in_kg_per_second,
            mass_flow_hot_water_in_kg_per_second=hot_water.mass_flow_hot_water_in_kg_per_second,
            cools=True,
            defrost_heat_to_ambient_in_watt=hot_water.defrost_heat_to_ambient_in_watt,
            electrical_power_brine_pump_for_cooling_in_watt=cooling.electrical_power_brine_pump_in_watt,
            compressor_running_share=min(
                hot_water.compressor_running_share + cooling.compressor_running_share, 1.0
            ),
        )

    @staticmethod
    def idle(conditions: HeatPumpStepConditions) -> "HeatPumpOperation":
        """Return a step with the machine off: no heat, no electricity, both circuits idle at their returns.

        The COP and EER are 0 rather than undefined, since post-processing cannot read a missing value.
        """
        return HeatPumpOperation(
            thermal_power_space_heating_in_watt=0.0,
            thermal_power_hot_water_in_watt=0.0,
            electrical_power_space_heating_in_watt=0.0,
            electrical_power_hot_water_in_watt=0.0,
            electrical_power_cooling_in_watt=0.0,
            electrical_power_brine_pump_in_watt=0.0,
            electrical_power_heating_rod_in_watt=0.0,
            cop=0.0,
            eer=0.0,
            outlet_temperature_space_heating_in_celsius=conditions.space_heating_return_temperature_in_celsius,
            outlet_temperature_hot_water_in_celsius=conditions.hot_water_return_temperature_in_celsius,
            mass_flow_space_heating_in_kg_per_second=0.0,
            mass_flow_hot_water_in_kg_per_second=0.0,
            cools=False,
            defrost_heat_to_ambient_in_watt=0.0,
        )


@dataclass(frozen=True)
class HeatPumpEnergyTotals:

    """The heat pump's thermal and electrical energies of one step and its running totals after it, in Wh.

    A thermal running total grows by the step's heat, net of a defrost's draw, in a heating or idle step and by its
    magnitude in a cooling step; an electrical running total grows by the step's electricity.
    """

    #: The heat of both circuits in the step, in Wh.
    thermal_total_in_watt_hour: float
    #: The heat of the space-heating circuit in the step, in Wh.
    thermal_space_heating_in_watt_hour: float
    #: The heat of the hot-water circuit in the step, in Wh.
    thermal_hot_water_in_watt_hour: float
    #: All electricity of the step, in Wh.
    electrical_total_in_watt_hour: float
    #: The compressor's electricity for space heating in the step, in Wh.
    electrical_space_heating_in_watt_hour: float
    #: The compressor's electricity for hot water in the step, in Wh.
    electrical_hot_water_in_watt_hour: float
    #: The running total of the heat of both circuits, in Wh.
    cumulative_thermal_total_in_watt_hour: float
    #: The running total of the space-heating heat, in Wh.
    cumulative_thermal_space_heating_in_watt_hour: float
    #: The running total of the hot-water heat, in Wh.
    cumulative_thermal_hot_water_in_watt_hour: float
    #: The running total of all electricity, in Wh.
    cumulative_electrical_total_in_watt_hour: float
    #: The running total of the space-heating electricity, in Wh.
    cumulative_electrical_space_heating_in_watt_hour: float
    #: The running total of the hot-water electricity, in Wh.
    cumulative_electrical_hot_water_in_watt_hour: float

    @classmethod
    def after_step(
        cls,
        *,
        operation: HeatPumpOperation,
        seconds_per_timestep: int,
        seconds_per_hour: float,
        start_up_loss_total_in_joule: float,
        start_up_loss_space_heating_in_joule: float,
        start_up_loss_hot_water_in_joule: float,
        previous_cumulative_thermal_total_in_watt_hour: float,
        previous_cumulative_thermal_space_heating_in_watt_hour: float,
        previous_cumulative_thermal_hot_water_in_watt_hour: float,
        previous_cumulative_electrical_total_in_watt_hour: float,
        previous_cumulative_electrical_space_heating_in_watt_hour: float,
        previous_cumulative_electrical_hot_water_in_watt_hour: float,
    ) -> "HeatPumpEnergyTotals":
        """Compute step thermal/electrical energies and updated running totals in Wh."""
        thermal_total = operation.total_thermal_power_in_watt * seconds_per_timestep / seconds_per_hour
        thermal_sh = operation.thermal_power_space_heating_in_watt * seconds_per_timestep / seconds_per_hour
        thermal_dhw = operation.thermal_power_hot_water_in_watt * seconds_per_timestep / seconds_per_hour
        el_total = (operation.total_electrical_power_in_watt * seconds_per_timestep + start_up_loss_total_in_joule) / seconds_per_hour
        el_sh = (operation.electrical_power_space_heating_in_watt * seconds_per_timestep + start_up_loss_space_heating_in_joule) / seconds_per_hour
        el_dhw = (operation.electrical_power_hot_water_in_watt * seconds_per_timestep + start_up_loss_hot_water_in_joule) / seconds_per_hour
        sh_sign = -1.0 if operation.cools else 1.0
        return cls(
            thermal_total_in_watt_hour=thermal_total,
            thermal_space_heating_in_watt_hour=thermal_sh,
            thermal_hot_water_in_watt_hour=thermal_dhw,
            electrical_total_in_watt_hour=el_total,
            electrical_space_heating_in_watt_hour=el_sh,
            electrical_hot_water_in_watt_hour=el_dhw,
            cumulative_thermal_total_in_watt_hour=previous_cumulative_thermal_total_in_watt_hour + thermal_dhw + sh_sign * thermal_sh,
            cumulative_thermal_space_heating_in_watt_hour=previous_cumulative_thermal_space_heating_in_watt_hour + sh_sign * thermal_sh,
            cumulative_thermal_hot_water_in_watt_hour=previous_cumulative_thermal_hot_water_in_watt_hour + thermal_dhw,
            cumulative_electrical_total_in_watt_hour=previous_cumulative_electrical_total_in_watt_hour + abs(el_total),
            cumulative_electrical_space_heating_in_watt_hour=previous_cumulative_electrical_space_heating_in_watt_hour + abs(el_sh),
            cumulative_electrical_hot_water_in_watt_hour=previous_cumulative_electrical_hot_water_in_watt_hour + abs(el_dhw),
        )
