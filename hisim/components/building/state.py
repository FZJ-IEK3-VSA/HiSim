"""The state of the building between two time steps."""

from typing import Optional


class BuildingState:
    """What the building carries from one step into the next: two temperatures, the windows and how warm the house has been heated."""

    def __init__(
        self,
        *,
        thermal_mass_temperature_in_celsius: float,
        thermal_capacitance_in_joule_per_kelvin: float,
        indoor_air_temperature_in_celsius: float,
        windows_are_open: bool = False,
        warmest_heating_set_temperature_in_celsius: Optional[float] = None,
    ) -> None:
        """Construct all the neccessary attributes for the BuildingState object.

        The two temperatures and the windows are the values the state carries from one step into the next. At the start
        of a step they are the values the previous step ended at (on the first step the configured initial temperature
        and shut windows); ``Building.i_simulate`` replaces them with this step's values, which the next step then
        starts from.

        Args:
            thermal_mass_temperature_in_celsius: The thermal mass temperature the state carries into the next step,
                in °C.
            thermal_capacitance_in_joule_per_kelvin: The thermal mass's heat capacity, in J/K.
            indoor_air_temperature_in_celsius: The indoor air temperature the state carries into the next step, in °C.
            windows_are_open: Whether the occupants leave the windows open into the next step.
            warmest_heating_set_temperature_in_celsius: The highest heating set temperature since the heating season
                began, in °C; None outside the season.
        """
        # this is labeled as t_m in the paper [1] (** Check header)
        self.thermal_mass_temperature_in_celsius: float = thermal_mass_temperature_in_celsius
        self.indoor_air_temperature_in_celsius: float = indoor_air_temperature_in_celsius
        self.windows_are_open: bool = windows_are_open
        self.warmest_heating_set_temperature_in_celsius: Optional[float] = warmest_heating_set_temperature_in_celsius

        # this is labeled as c_m in the paper [1] (** Check header)
        self.thermal_capacitance_in_joule_per_kelvin: float = thermal_capacitance_in_joule_per_kelvin

    def calc_stored_thermal_power_in_watt(
        self,
    ) -> float:
        """Calculate the thermal power stored by the thermal mass per second."""
        return (self.thermal_mass_temperature_in_celsius * self.thermal_capacitance_in_joule_per_kelvin) / 3600

    def self_copy(
        self,
    ) -> "BuildingState":
        """Copy the Building State."""
        return BuildingState(
            thermal_mass_temperature_in_celsius=self.thermal_mass_temperature_in_celsius,
            thermal_capacitance_in_joule_per_kelvin=self.thermal_capacitance_in_joule_per_kelvin,
            indoor_air_temperature_in_celsius=self.indoor_air_temperature_in_celsius,
            windows_are_open=self.windows_are_open,
            warmest_heating_set_temperature_in_celsius=self.warmest_heating_set_temperature_in_celsius,
        )

    def heated_up_to_in_celsius(self, is_heating_season: bool, set_heating_temperature_in_celsius: float) -> float:
        """Return how warm the house is heated on purpose, in °C, and remember it for the next step.

        In the heating season it is the highest heating set temperature since the season began. The occupants measure by it
        whether the room is too warm: an energy manager raises the set temperature while there is surplus electricity, and
        when it takes the raise back the house still holds the heat it was told to store. For example, after a raise from
        22 to 24 °C it stays 24 °C, and airing leaves the stored heat in the house. Outside the season it is the set
        temperature of the step, and the next season starts anew.

        A night setback does not count, because it only lowers the set temperature.

        Args:
            is_heating_season: Whether this day belongs to the heating season.
            set_heating_temperature_in_celsius: The effective heating set temperature of this step, in °C.
        """
        if not is_heating_season:
            self.warmest_heating_set_temperature_in_celsius = None
            return set_heating_temperature_in_celsius
        if self.warmest_heating_set_temperature_in_celsius is not None:
            set_heating_temperature_in_celsius = max(set_heating_temperature_in_celsius, self.warmest_heating_set_temperature_in_celsius)
        self.warmest_heating_set_temperature_in_celsius = set_heating_temperature_in_celsius
        return set_heating_temperature_in_celsius
