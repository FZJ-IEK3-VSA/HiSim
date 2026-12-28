"""Diverter valve for dual-circuit heat generators switching between space heating and domestic hot water.

A dual-circuit generator (a boiler, an electric heater or a district-heating substation) feeds a space-heating
circuit, a domestic hot-water cylinder, or both in parallel when configured to allow simultaneous operation.
:class:`DiverterValve` holds the mode selection, the two-point hot-water latch and the lift of a hot-water charge, which
those controllers share.
"""

import math
from dataclasses import dataclass
from typing import ClassVar, Optional, Tuple

from hisim import loadtypes as lt
from hisim.subcomponents.base import Subcomponent


@dataclass(frozen=True, kw_only=True)
class DiverterValve(Subcomponent):
    """Diverter valve switching a dual-circuit generator between space heating and domestic hot water.

    Without the parallel option a hot-water charge has priority over space heating; with it both circuits may run
    together. The hot-water side uses a two-point latch (:meth:`hot_water_charge_needed`), and the space-heating side
    asks for heat during the heating season while its water is below set temperature plus hysteresis
    (:meth:`space_heating_needed`). Each controller builds its valve once, with its set temperature and its hysteresis.

    Args:
        dhw_set_temperature_in_celsius: The warm-water temperature a charge ends at, in °C.
        hysteresis_in_kelvin: How far below the set temperature a charge starts, in K, and how far above its own set
            temperature the space-heating water still asks for heat.
        with_domestic_hot_water_preparation: Whether the generator has a hot-water tank. Without one no charge ever runs.
        parallel_space_heating_and_dhw_option: Whether both circuits may be heated at once.
    """

    #: The controller modes in which a hot-water charge is running: the latch keeps it going up to the set temperature,
    #: and a generator runs its hot-water circuit in exactly these modes.
    CHARGING_MODES: ClassVar[Tuple[lt.HeatingMode, ...]] = (
        lt.HeatingMode.DOMESTIC_HOT_WATER,
        lt.HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL,
    )

    dhw_set_temperature_in_celsius: float
    hysteresis_in_kelvin: float
    with_domestic_hot_water_preparation: bool
    parallel_space_heating_and_dhw_option: bool = False

    def __post_init__(self) -> None:
        """Refuse an impossible set temperature, or a hysteresis outside ``0 < hysteresis < set temperature``, naming the value.

        The switch-on point of a hot-water charge is the set temperature less the hysteresis
        (:meth:`hot_water_charge_needed`). A negative hysteresis moves it above the set temperature, so a 60 °C tank
        with -5 K charges to 65 °C; zero makes the latch a one-point control that starts and ends a charge at the same
        temperature; a hysteresis at or above the set temperature puts the switch-on point at or below 0 °C, so no
        charge ever starts. For example, the shipped 10 K and 15 K at a 60 °C set temperature are accepted, 0 K and
        60 K are refused.

        Raises:
            ValueError: If the set temperature is not a finite number above 0 °C, or the hysteresis is not above 0 K and
                below the set temperature. The message names the hysteresis as the controllers' configurations do.
        """
        if not 0.0 < self.dhw_set_temperature_in_celsius < math.inf:
            raise ValueError(
                "A diverter valve needs a finite dhw_set_temperature_in_celsius above 0 °C, "
                f"got {self.dhw_set_temperature_in_celsius!r} °C."
            )
        if not 0.0 < self.hysteresis_in_kelvin < self.dhw_set_temperature_in_celsius:
            raise ValueError(
                "A dual-circuit controller needs hysteresis_water_temperature_offset above 0 K and below its "
                f"{self.dhw_set_temperature_in_celsius} °C warm-water set temperature, got "
                f"{self.hysteresis_in_kelvin!r} K: a hot-water charge starts at the set "
                "temperature less this hysteresis, so a negative value charges above the set temperature, 0 starts "
                "and ends a charge at one point, and a value at or above the set temperature never starts one."
            )

    def determine_operating_mode(
        self,
        *,
        current_controller_mode: lt.HeatingMode,
        space_heating_requested: bool,
        dhw_storage_temperature_in_celsius: Optional[float],
    ) -> lt.HeatingMode:
        """Return the mode a dual-circuit generator's diverter valve sets for this step.

        A dual-circuit generator (a boiler, an electric heater, a district-heating substation) heats either its
        space-heating circuit or the hot-water tank, or both at once if ``parallel_space_heating_and_dhw_option`` is
        set. Without the parallel option a hot-water charge has priority over space heating. Whether the tank needs a
        charge is :meth:`hot_water_charge_needed`. A controller whose space heating has a water circuit asks for it with
        :meth:`space_heating_needed`; the electric heater, which has none, asks for it in the whole heating season. For
        example, with the parallel option, a tank at 44 °C (60 °C set, 15 K hysteresis) on a winter day gives the
        parallel mode, and the parallel charge goes on up to 60 °C.

        Args:
            current_controller_mode: The controller's mode at the start of the step.
            space_heating_requested: Whether the space-heating circuit asks for heat in this step.
            dhw_storage_temperature_in_celsius: The hot-water tank's temperature, in °C; None exactly for a generator
                without a tank.

        Returns:
            The mode for this step.

        Raises:
            ValueError: If the temperature of a tank is missing, or one is given without a tank. Without this a missing
                temperature would switch the hot water off without a word.
        """
        if (dhw_storage_temperature_in_celsius is None) == self.with_domestic_hot_water_preparation:
            raise ValueError(
                "The diverter valve needs the hot-water tank's temperature with a tank and None without one, got "
                f"{dhw_storage_temperature_in_celsius!r} with "
                f"with_domestic_hot_water_preparation={self.with_domestic_hot_water_preparation!r}."
            )
        needs_dhw_heating = dhw_storage_temperature_in_celsius is not None and self.hot_water_charge_needed(
            controller_mode=current_controller_mode, storage_temperature_in_celsius=dhw_storage_temperature_in_celsius
        )
        if needs_dhw_heating:
            if space_heating_requested and self.parallel_space_heating_and_dhw_option:
                return lt.HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL
            return lt.HeatingMode.DOMESTIC_HOT_WATER  # hot water has priority
        return lt.HeatingMode.SPACE_HEATING if space_heating_requested else lt.HeatingMode.OFF

    def space_heating_needed(
        self, *, is_heating_season: bool, water_temperature_in_celsius: float, set_temperature_in_celsius: float
    ) -> bool:
        """Return whether the space-heating circuit asks for heat: in the heating season, below set plus hysteresis.

        For example, with a 35 °C set temperature and a 10 K hysteresis, a buffer at 40 °C on a winter day asks for
        heat, one at 45 °C does not, and no buffer asks for heat outside the heating season.

        Args:
            is_heating_season: Whether the day is in the heating season. It comes from the heating curve.
            water_temperature_in_celsius: The space-heating water temperature, in °C: a buffer's or the distribution
                water's.
            set_temperature_in_celsius: The space-heating set temperature, in °C.

        Returns:
            Whether space heating is needed.
        """
        return is_heating_season and water_temperature_in_celsius < set_temperature_in_celsius + self.hysteresis_in_kelvin

    def hot_water_charge_needed(self, *, controller_mode: lt.HeatingMode, storage_temperature_in_celsius: float) -> bool:
        """Return whether the hot-water tank is to be charged in this step, from its temperature and the current mode.

        The rule is a two-point control with a latch. A charge starts when the tank is below the switch-on point, the
        set temperature less the hysteresis. A charge that is running, in the hot-water mode alone or in parallel
        with space heating (:attr:`CHARGING_MODES`), goes on until the tank reaches the set temperature. For example,
        with a 60 °C set temperature and a 15 K hysteresis, a tank at 44 °C starts a charge, a tank at 50 °C goes on
        charging if a charge is running and stays idle otherwise, and a tank at 60 °C ends the charge.

        Why the parallel mode latches too: a charge beside space heating would otherwise end at the switch-on point
        and top the tank up to 45 °C instead of charging it to 60 °C.

        Args:
            controller_mode: The controller's mode at the start of the step.
            storage_temperature_in_celsius: The tank's temperature, in °C.

        Returns:
            Whether the tank is charged in this step.
        """
        if storage_temperature_in_celsius < self.dhw_set_temperature_in_celsius - self.hysteresis_in_kelvin:
            return True
        return controller_mode in self.CHARGING_MODES and storage_temperature_in_celsius < self.dhw_set_temperature_in_celsius

    def hot_water_lift_in_kelvin(self, *, storage_temperature_in_celsius: float) -> float:
        """Return the lift a hot-water charge asks a dual-circuit generator for, from the tank's temperature, in K.

        The lift is the tank's distance below the set temperature plus the hysteresis. A tank at or above the set
        temperature still gets the hysteresis as its lift, since the generator cannot cool. For example, with a 60 °C set
        temperature and a 15 K hysteresis, a tank at 50 °C asks for 25 K, one at 62 °C for 15 K.

        Args:
            storage_temperature_in_celsius: The tank's start-of-step temperature, in °C.

        Returns:
            The lift, in K.
        """
        return max(self.dhw_set_temperature_in_celsius - storage_temperature_in_celsius, 0.0) + self.hysteresis_in_kelvin
