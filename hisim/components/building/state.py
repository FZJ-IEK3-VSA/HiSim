"""The state of the building between two time steps."""


class BuildingState:
    """What the building carries from one step into the next: two temperatures."""

    def __init__(
        self,
        *,
        thermal_mass_temperature_in_celsius: float,
        indoor_air_temperature_in_celsius: float,
    ) -> None:
        """Construct all the necessary attributes for the BuildingState object.

        At the start of a step the two temperatures are the values the previous step ended at (on the first step the
        configured initial temperature); ``Building.i_simulate`` replaces them with this step's values, which the next step
        then starts from.

        Args:
            thermal_mass_temperature_in_celsius: The thermal mass temperature the state carries into the next step,
                in °C.
            indoor_air_temperature_in_celsius: The indoor air temperature the state carries into the next step, in °C.
        """
        # this is labeled as t_m in the paper [1] (** Check header)
        self.thermal_mass_temperature_in_celsius: float = thermal_mass_temperature_in_celsius
        self.indoor_air_temperature_in_celsius: float = indoor_air_temperature_in_celsius

    def self_copy(
        self,
    ) -> "BuildingState":
        """Copy the Building State."""
        return BuildingState(
            thermal_mass_temperature_in_celsius=self.thermal_mass_temperature_in_celsius,
            indoor_air_temperature_in_celsius=self.indoor_air_temperature_in_celsius,
        )
