"""The cooling a house needs on the days with the highest cooling load, from which an air conditioner is sized.

The house is computed hour by hour over a whole weather year with the 5R1C network of EN ISO 13790 that the ``Building``
component simulates. A house warms up over several days and gets much of its heat through the windows, so one hour's outside
temperature would not give its load.
"""

from dataclasses import dataclass
from typing import ClassVar

import numpy as np

from hisim.components.building.information import BuildingInformation
from hisim.components.building.rc_network import BuildingRcNetwork


@dataclass(frozen=True)
class CoolingLoadYear:
    """What the weather does to one house in every hour of a year; each array starts at a midnight and holds whole days.

    Args:
        temperature_outside_in_celsius: The outside temperature.
        solar_gains_in_watt: The heat the sun brings in through all windows.
        is_heating_season: Whether the hour belongs to the heating season, in which nothing is cooled.
    """

    temperature_outside_in_celsius: np.ndarray
    solar_gains_in_watt: np.ndarray
    is_heating_season: np.ndarray


class DesignCoolingLoad(BuildingRcNetwork):
    """The cooling power that keeps one house at its cooling set point on all but the three days with the highest load."""

    SECONDS_PER_HOUR: ClassVar[int] = 3600
    HOURS_PER_DAY: ClassVar[int] = 24
    #: The rank of the day whose highest hour sizes the unit. The three days above it are allowed to become warmer than the
    #: set point, as heat waves are when a unit is sized for outside conditions exceeded in 0.4 to 1 % of the hours.
    RANK_OF_THE_DESIGN_DAY: ClassVar[int] = 4

    #: The heat of people and devices, averaged over the day: ASHRAE Handbook Fundamentals 2017, chapter 17, eq. (3),
    #: converted from Btu/h and square feet.
    INTERNAL_GAINS_OF_A_DWELLING_IN_WATT: ClassVar[float] = 136.0
    INTERNAL_GAINS_IN_WATT_PER_M2: ClassVar[float] = 2.2
    INTERNAL_GAINS_IN_WATT_PER_RESIDENT: ClassVar[float] = 22.0

    #: The places of the room air's and the thermal mass's temperature in the result of ``calc_crank_nicolson``.
    AIR: ClassVar[int] = 2
    MASS_AT_THE_END: ClassVar[int] = 5

    def __init__(self, information: BuildingInformation) -> None:
        """Take the conductances of the house, with closed windows, and hourly steps."""
        self.my_building_information = information
        self.seconds_per_timestep = self.SECONDS_PER_HOUR
        (
            self.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin,
            self.internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin,
            _,
            self.external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin,
            self.heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin,
            self.thermal_conductance_by_ventilation_in_watt_per_kelvin,
        ) = self.get_conductances()
        # The share the Building component loses too (GainsLostThroughWindowsInWatt).
        self.share_of_gains_lost_through_windows = self.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin / (
            information.heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin
            * information.total_internal_surface_area_in_m2
        )

    @classmethod
    def in_watt(
        cls, information: BuildingInformation, year: CoolingLoadYear, *, set_point_in_celsius: float, number_of_residents: int
    ) -> float:
        """Return the cooling power a house needs in the highest hour of the day with the fourth highest load, in W.

        The days are ranked by their load, not by the outside temperature: a cooler day with more sun can need more cooling.
        Days in the heating season count as days without a load. Example: a Dutch terraced house of 110 m2 as built needs
        3430 W at 25 °C, and a detached house in Dublin as built 0 W, because it never gets that warm.

        Args:
            information: The house.
            year: The weather of the year.
            set_point_in_celsius: The room temperature the house is cooled to.
            number_of_residents: How many people live in the house.
        """
        gains_in_watt = cls.internal_gains_in_watt(information.scaled_conditioned_floor_area_in_m2, number_of_residents)
        load_in_watt = cls(information).hourly_load_in_watt(year, gains_in_watt, set_point_in_celsius)
        cooled_in_watt = np.where(year.is_heating_season, 0.0, load_in_watt)
        highest_of_each_day_in_watt = cooled_in_watt.reshape(-1, cls.HOURS_PER_DAY).max(axis=1)
        return float(np.sort(highest_of_each_day_in_watt)[-cls.RANK_OF_THE_DESIGN_DAY])

    @classmethod
    def internal_gains_in_watt(cls, floor_area_in_m2: float, number_of_residents: int) -> float:
        """Return the mean heat of people and devices in a dwelling, in W; 444 W for two people on 120 m2."""
        return (
            cls.INTERNAL_GAINS_OF_A_DWELLING_IN_WATT
            + cls.INTERNAL_GAINS_IN_WATT_PER_M2 * floor_area_in_m2
            + cls.INTERNAL_GAINS_IN_WATT_PER_RESIDENT * number_of_residents
        )

    def hourly_load_in_watt(self, year: CoolingLoadYear, internal_gains_in_watt: float, set_point_in_celsius: float) -> np.ndarray:
        """Return the cooling power that keeps the room at the set point in every hour, in W, 0 where it stays below.

        The room is held on days of the heating season too. Otherwise the first hour after such a day would cool down a house
        that warmed up for days, and that one hour would size the unit.

        Args:
            year: The weather of the year.
            internal_gains_in_watt: The heat of people and devices.
            set_point_in_celsius: The room temperature the house is cooled to.
        """
        ventilation_in_watt_per_kelvin = self.thermal_conductance_by_ventilation_in_watt_per_kelvin
        # The air temperature is linear in the heat, so in a house at 0 °C all over, 1 W gives its rise per watt.
        rise_in_kelvin_per_watt = self.calc_crank_nicolson(0.0, 0.0, 0.0, 0.0, 1.0, ventilation_in_watt_per_kelvin)[self.AIR]
        mass_temperature_in_celsius = set_point_in_celsius
        load_in_watt = np.zeros(len(year.temperature_outside_in_celsius))
        hours = zip(year.temperature_outside_in_celsius.tolist(), year.solar_gains_in_watt.tolist())
        for hour, (temperature_outside_in_celsius, solar_gains_in_watt) in enumerate(hours):
            state = (internal_gains_in_watt, solar_gains_in_watt, temperature_outside_in_celsius, mass_temperature_in_celsius)
            step = self.calc_crank_nicolson(*state, 0.0, ventilation_in_watt_per_kelvin)
            if step[self.AIR] > set_point_in_celsius:
                load_in_watt[hour] = (step[self.AIR] - set_point_in_celsius) / rise_in_kelvin_per_watt
                step = self.calc_crank_nicolson(*state, -load_in_watt[hour], ventilation_in_watt_per_kelvin)
            mass_temperature_in_celsius = step[self.MASS_AT_THE_END]
        return load_in_watt
