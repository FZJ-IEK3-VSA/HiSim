"""One household's LoadProfileGenerator result as HiSim caches it: the minute profile.

:class:`LpgMinuteProfile` is what one cache entry of the profile store holds (:mod:`hisim.lpg.store`): the result of
one calcspec (:class:`hisim.lpg.calcspec.LpgCalcSpec`). Its fields are the entry's layout, which the Rust engine
reads too (``roadmap/preparation_phase_spec.md``, D11). This module and :mod:`hisim.lpg.result_files` are the code
fingerprinted into the entry's key, so an edit to either makes every entry miss once.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Union


@dataclass(frozen=True)
class LpgMinuteProfile:
    """One household's profile as the LoadProfileGenerator wrote it: one value per wall-clock minute it simulated.

    This is what the occupancy caches for a household it had the LoadProfileGenerator compute: every series it reads
    from the result files, before anything of the run is applied to it. Putting the minutes onto the run's
    standard-time clock, cutting out the run's window and averaging them to the run's timestep happen when the
    profile is read (:meth:`hisim.lpg.run_series.HouseholdRunSeries.of_household`),
    so one entry serves every window and every timestep of the year it was computed for. For example, the local
    generator's profile of CHR01 for any run in 2021 has 527 040 minutes, from 1 January 2021 00:00 to 1 January 2022
    23:59 on the wall clock.

    The series hold the values exactly as read, as plain lists, so that a JSON round trip gives the same values
    bit for bit (Python writes every float in its shortest exact form). The electricity is held twice, with and
    without the flexible appliances, because every calculation writes both; the run reads the one its
    configuration asks for (:meth:`hisim.lpg.run_series.HouseholdRunSeries.of_household`).
    """

    #: The wall-clock minute the profile starts at, ``StartTime`` of its activity files, ISO 8601 without a time zone.
    start_time: str
    #: The number of residents at a high activity level (awake) in each minute.
    persons_at_high_activity: List[float]
    #: The number of residents at a low activity level (asleep) in each minute.
    persons_at_low_activity: List[float]
    #: The household's electricity consumption in each minute, in kWh, with the washing machine and the dishwasher.
    electricity_per_minute_in_kwh: List[float]
    #: The household's electricity consumption in each minute, in kWh, without the washing machine and the dishwasher.
    electricity_without_flexible_appliances_per_minute_in_kwh: List[float]
    #: The household's warm-water draw in each minute, in l.
    warm_water_per_minute_in_liter: List[float]
    #: The heat the devices release into the building in each minute, in kWh.
    inner_device_heat_gains_per_minute_in_kwh: List[float]
    #: The flexibility events, the list the generator's JSON file holds; an empty dictionary if it wrote none.
    flexibility: Union[Dict[str, Any], List[Any]]
    #: The car's state per minute, the object the generator's JSON file holds; empty without a car.
    car_states: Union[Dict[str, Any], List[Any]]
    #: The car's location per minute, the object the generator's JSON file holds; empty without a car.
    car_locations: Union[Dict[str, Any], List[Any]]
    #: The car's driven distance per minute, the object the generator's JSON file holds; empty without a car.
    driving_distances: Union[Dict[str, Any], List[Any]]
