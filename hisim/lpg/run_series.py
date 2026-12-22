"""The series a household publishes, one value per timestep of the run.

:class:`OccupancySeries` is what the occupancy (:mod:`hisim.components.loadprofilegenerator_utsp_connector`) makes
of a minute profile once the run's window and timestep are applied.
"""

from typing import List, NamedTuple


class OccupancySeries(NamedTuple):
    """The five series an occupancy publishes, one value per timestep of the run."""

    #: The electrical power the household draws, in W.
    electricity_consumption: List[float]
    #: The heat the devices release into the building, in W.
    heating_by_devices: List[float]
    #: The warm water drawn in each timestep, in l.
    water_consumption: List[float]
    #: The residents' body heat, in W.
    heating_by_residents: List[float]
    #: The number of residents at home.
    number_of_residents: List[float]
