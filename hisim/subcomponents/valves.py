"""Diverter valve for dual-circuit heat generators switching between space heating and domestic hot water.

A dual-circuit generator (a boiler, an electric heater or a district-heating substation) feeds a space-heating
circuit, a domestic hot-water cylinder, or both in parallel when configured to allow simultaneous operation.
:class:`DiverterValve` holds the mode-selection logic, the two-point hot-water latch and the hysteresis validation
shared across those controllers.
"""

import math
from typing import ClassVar, Optional, Tuple

from hisim import loadtypes as lt
from hisim.subcomponents.base import Subcomponent


class DiverterValve(Subcomponent):
    """Diverter valve switching a dual-circuit generator between space heating and domestic hot water.

    Without the parallel option a hot-water charge has priority over space heating; with it both circuits may run
    together. The hot-water side uses a two-point latch (:meth:`hot_water_charge_needed`), and the space-heating side
    asks for heat during the heating season while its water is below set temperature plus hysteresis
    (:meth:`space_heating_needed`).
    """

    #: The controller modes in which a hot-water charge is running: the latch keeps it going up to the set temperature,
    #: and a generator runs its hot-water circuit in exactly these modes.
    CHARGING_MODES: ClassVar[Tuple[lt.HeatingMode, ...]] = (
        lt.HeatingMode.DOMESTIC_HOT_WATER,
        lt.HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL,
    )

    @staticmethod
    def determine_operating_mode(
        *,
        with_domestic_hot_water_preparation: bool,
        current_controller_mode: lt.HeatingMode,
        is_heating_season: bool,
        space_heating_water_temperature_in_celsius: float,
        space_heating_set_temperature_in_celsius: float,
        dhw_storage_temperature_in_celsius: Optional[float],
        dhw_set_temperature_in_celsius: Optional[float],
        hysteresis_in_kelvin: float,
        parallel_space_heating_and_dhw_option: bool = False,
    ) -> lt.HeatingMode:
        """Return the mode a dual-circuit generator's diverter valve sets for this step, from two water temperatures.

        The two temperatures are the space-heating water temperature (a buffer's, the distribution water's, or 0 for
        the electric heater, which has neither) and the hot-water tank's.

        A dual-circuit generator (a boiler, an electric heater, a district-heating substation) heats either its
        space-heating circuit or the hot-water tank, or both at once if ``parallel_space_heating_and_dhw_option`` is
        set. Without the parallel option a hot-water charge has priority over space heating. Whether the tank needs a
        charge is :meth:`hot_water_charge_needed`; space heating is needed in the heating season while the water is
        below its set temperature plus the hysteresis. The heating season comes from the heating curve. For example,
        with the parallel option, a tank at 44 °C (60 °C set, 15 K hysteresis) on a winter day gives the parallel mode,
        and the parallel charge goes on up to 60 °C.

        Args:
            with_domestic_hot_water_preparation: Whether the generator has a hot-water tank at all.
            current_controller_mode: The controller's mode at the start of the step.
            is_heating_season: Whether the day is in the heating season, in which space heating runs at all.
            space_heating_water_temperature_in_celsius: The space-heating water temperature, in °C: a buffer's, the
                distribution water's, or 0 for the electric heater.
            space_heating_set_temperature_in_celsius: The space-heating set temperature, in °C.
            dhw_storage_temperature_in_celsius: The hot-water tank's temperature, in °C, or None without a tank.
            dhw_set_temperature_in_celsius: The hot-water set temperature, in °C, or None without a tank.
            hysteresis_in_kelvin: The controller's temperature hysteresis offset, in K.
            parallel_space_heating_and_dhw_option: Whether both circuits may be heated at once.

        Returns:
            The mode for this step.

        Raises:
            ValueError: If domestic hot-water preparation is enabled without both a tank temperature and a set
                temperature.
        """
        needs_space_heating = DiverterValve.space_heating_needed(
            is_heating_season=is_heating_season,
            water_temperature_in_celsius=space_heating_water_temperature_in_celsius,
            set_temperature_in_celsius=space_heating_set_temperature_in_celsius,
            hysteresis_in_kelvin=hysteresis_in_kelvin,
        )
        needs_dhw_heating = False
        if with_domestic_hot_water_preparation:
            if dhw_storage_temperature_in_celsius is None or dhw_set_temperature_in_celsius is None:
                raise ValueError(
                    "DiverterValve.determine_operating_mode requires both dhw_storage_temperature_in_celsius and "
                    "dhw_set_temperature_in_celsius when with_domestic_hot_water_preparation is True, got "
                    f"{dhw_storage_temperature_in_celsius!r} °C and {dhw_set_temperature_in_celsius!r} °C."
                )
            needs_dhw_heating = DiverterValve.hot_water_charge_needed(
                controller_mode=current_controller_mode,
                storage_temperature_in_celsius=dhw_storage_temperature_in_celsius,
                set_temperature_in_celsius=dhw_set_temperature_in_celsius,
                hysteresis_in_kelvin=hysteresis_in_kelvin,
            )
        mode = lt.HeatingMode.OFF

        if not parallel_space_heating_and_dhw_option:
            if needs_dhw_heating:
                mode = lt.HeatingMode.DOMESTIC_HOT_WATER  # DHW has priority
            elif needs_space_heating:
                mode = lt.HeatingMode.SPACE_HEATING
        elif needs_dhw_heating and needs_space_heating:
            mode = lt.HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL
        elif needs_dhw_heating:
            mode = lt.HeatingMode.DOMESTIC_HOT_WATER
        elif needs_space_heating:
            mode = lt.HeatingMode.SPACE_HEATING

        return mode

    @staticmethod
    def space_heating_needed(
        *,
        is_heating_season: bool,
        water_temperature_in_celsius: float,
        set_temperature_in_celsius: float,
        hysteresis_in_kelvin: float,
    ) -> bool:
        """Return whether the space-heating circuit asks for heat: in the heating season, below set plus hysteresis.

        For example, with a 35 °C set temperature and a 10 K hysteresis, a buffer at 40 °C on a winter day asks for
        heat, one at 45 °C does not, and no buffer asks for heat outside the heating season.

        Args:
            is_heating_season: Whether the day is in the heating season.
            water_temperature_in_celsius: The space-heating water temperature, in °C.
            set_temperature_in_celsius: The space-heating set temperature, in °C.
            hysteresis_in_kelvin: The controller's hysteresis, in K.

        Returns:
            Whether space heating is needed.
        """
        return is_heating_season and water_temperature_in_celsius < set_temperature_in_celsius + hysteresis_in_kelvin

    @staticmethod
    def hot_water_charge_needed(
        *,
        controller_mode: lt.HeatingMode,
        storage_temperature_in_celsius: float,
        set_temperature_in_celsius: float,
        hysteresis_in_kelvin: float,
    ) -> bool:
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
            set_temperature_in_celsius: The warm-water temperature a charge ends at, in °C.
            hysteresis_in_kelvin: How far below the set temperature a charge starts, in K.

        Returns:
            Whether the tank is charged in this step.
        """
        if storage_temperature_in_celsius < set_temperature_in_celsius - hysteresis_in_kelvin:
            return True
        return controller_mode in DiverterValve.CHARGING_MODES and storage_temperature_in_celsius < set_temperature_in_celsius

    @staticmethod
    def require_valid_hysteresis(
        *,
        hysteresis_in_kelvin: float,
        set_temperature_in_celsius: float,
        field_name: str,
        controller_description: str,
    ) -> None:
        """Refuse a hysteresis outside ``0 < hysteresis < set temperature``, naming the field and the value.

        The switch-on point of a hot-water charge is the set temperature less the hysteresis
        (:meth:`hot_water_charge_needed`). A negative hysteresis moves it above the set temperature, so a 60 °C tank
        with -5 K charges to 65 °C; zero makes the latch a one-point control that starts and ends a charge at the same
        temperature; a hysteresis at or above the set temperature puts the switch-on point at or below 0 °C, so no
        charge ever starts. For example, the shipped 10 K and 15 K at a 60 °C set temperature are accepted, 0 K and
        60 K are refused. A dual-circuit controller calls this when it is built, where it knows its set temperature.

        Args:
            hysteresis_in_kelvin: The configured hysteresis, in K.
            set_temperature_in_celsius: The warm-water temperature a charge ends at, in °C.
            field_name: The configuration field the hysteresis comes from, for the message.
            controller_description: Which controller is built, for the message, e.g. "The boiler's controller".

        Raises:
            ValueError: If the hysteresis is not a finite number above 0 K and below the set temperature.
        """
        if not math.isfinite(hysteresis_in_kelvin) or not 0.0 < hysteresis_in_kelvin < set_temperature_in_celsius:
            raise ValueError(
                f"{controller_description} needs {field_name} above 0 K and below its {set_temperature_in_celsius} °C "
                f"warm-water set temperature, got {hysteresis_in_kelvin!r} K: a hot-water charge starts at the set "
                "temperature less this hysteresis, so a negative value charges above the set temperature, 0 starts "
                "and ends a charge at one point, and a value at or above the set temperature never starts one."
            )
