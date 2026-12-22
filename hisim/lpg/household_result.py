"""One household's LoadProfileGenerator result as HiSim caches it: the minute series, the cars and the flexibility events.

:class:`LpgHouseholdResult` is what one cache entry of the profile store holds (:mod:`hisim.lpg.store`): the result of
one calcspec (:class:`hisim.lpg.calcspec.LpgCalcSpec`). It holds one :class:`LpgCarRecord` per car and one
:class:`LpgFlexibilityEvent` per run of a flexible appliance. The fields of the three classes are the entry's layout,
which the Rust engine reads too (``roadmap/preparation_phase_spec.md``, D11). This module and
:mod:`hisim.lpg.result_files` are the code fingerprinted into the entry's key, so an edit to either makes every entry
miss once.

The LoadProfileGenerator names devices, load types and places by guids as well, and draws most of them anew in every
run. No record holds one, so two runs of one calcspec give equal results.
"""

from dataclasses import dataclass
from typing import List


@dataclass(frozen=True)
class LpgCarRecord:
    """Where one car of the household is and how far it drives, one value per wall-clock minute of the household's result.

    Both series start at the result's :attr:`LpgHouseholdResult.start_time` and have as many values as its other series.
    Example: a car that drives to work at 08:00 for half an hour at 30 km/h has the location codes 1, then 30 times 0, then
    2, and 30 distances of 500 m.
    """

    #: The car's name as the LoadProfileGenerator writes it, e.g. ``Car 2, 22kW Charging Power, avg. Speed 30 km/h``.
    car_name: str
    #: The household's name as the LoadProfileGenerator writes it into the car's files, e.g. ``CHR01 Couple both at Work HH1``.
    household_name: str
    #: Where the car is in each minute: 1 at home, 2 at the workplace, 0 anywhere else, which includes driving.
    location_code_per_minute: List[int]
    #: The distance the car drives in each minute, in m.
    driven_distance_per_minute_in_meter: List[float]


@dataclass(frozen=True)
class LpgFlexibilityEvent:
    """One run of a flexible appliance: when it may start, how long it takes and what it uses in each of its minutes.

    The LoadProfileGenerator itself starts every run at its earliest start, so the sum of all events is the difference of
    the result's two electricity series. Example: a washing machine's run of 151 minutes that may start between the
    minutes 1084 and 2524 of the profile, which are 18:04 on 1 January and 18:04 on 2 January.

    The two starts count minutes from the result's :attr:`LpgHouseholdResult.start_time`. An earliest start can be
    negative, for a run that begins in the days the LoadProfileGenerator simulates before the profile, and a latest
    start can lie behind the profile's end. The latest start is a day after the earliest one, or earlier where the run would
    else overlap the appliance's next one. Where the LoadProfileGenerator itself lets two runs overlap by some minutes, the
    latest start is that much before the earliest one; the record keeps both as stated. Each series has one value per minute of
    the run, from its first to its last.
    """

    #: The appliance's name, e.g. ``Dishwasher NEFF SD6P1F (2011)``.
    device_name: str
    #: The appliance's category in the LoadProfileGenerator's catalogue, e.g. ``Kitchen equipment / Dishwashers``.
    device_category_name: str
    #: The earliest minute the run may start in, counted from the profile's start.
    earliest_start_in_minutes_after_profile_start: int
    #: The latest minute the run may start in, counted from the profile's start.
    latest_start_in_minutes_after_profile_start: int
    #: How long the run takes, in minutes.
    duration_in_minutes: int
    #: The electric power the appliance draws in each minute of the run, in W.
    electricity_per_minute_in_watt: List[float]
    #: The heat the appliance releases into the building in each minute of the run, in W.
    inner_device_heat_gains_per_minute_in_watt: List[float]
    #: The warm water the appliance draws in each minute of the run, in l; 0 for an appliance that heats cold water itself.
    warm_water_per_minute_in_liter: List[float]


@dataclass(frozen=True)
class LpgHouseholdResult:
    """One household as the LoadProfileGenerator wrote it: one value per wall-clock minute it simulated.

    This is what is cached for a household the LoadProfileGenerator computed: everything HiSim reads from the result
    files, before anything of the run is applied to it. Putting the minutes onto the run's
    standard-time clock, cutting out the run's window and averaging them to the run's timestep happen when the
    result is read (:meth:`hisim.lpg.run_series.HouseholdRunSeries.of_household`),
    so one entry serves every window and every timestep of the year it was computed for. For example, the local
    generator's result of CHR01 for any run in 2021 has 527 040 minutes, from 1 January 2021 00:00 to 1 January 2022
    23:59 on the wall clock.

    The series hold the values exactly as read, as plain lists, so that a JSON round trip gives the same values
    bit for bit (Python writes every float in its shortest exact form). The electricity is held twice, with and
    without the flexible appliances, because every calculation writes both; the run reads the one its
    configuration asks for (:meth:`hisim.lpg.run_series.HouseholdRunSeries.of_household`). The flexible appliances are those
    the LoadProfileGenerator's catalogue marks as such: in CHR01 the washing machine, the dryer and the dishwasher.
    """

    #: The wall-clock minute the profile starts at, ``StartTime`` of its activity files, ISO 8601 without a time zone.
    start_time: str
    #: The number of residents at a high activity level (awake) in each minute.
    persons_at_high_activity: List[float]
    #: The number of residents at a low activity level (asleep) in each minute.
    persons_at_low_activity: List[float]
    #: The household's electricity consumption in each minute, in kWh, with the flexible appliances.
    electricity_per_minute_in_kwh: List[float]
    #: The household's electricity consumption in each minute, in kWh, without the flexible appliances.
    electricity_without_flexible_appliances_per_minute_in_kwh: List[float]
    #: The household's warm-water draw in each minute, in l.
    warm_water_per_minute_in_liter: List[float]
    #: The heat the devices release into the building in each minute, in kWh.
    inner_device_heat_gains_per_minute_in_kwh: List[float]
    #: The household's cars, sorted by name; empty for a household without a car.
    cars: List[LpgCarRecord]
    #: The runs of the flexible appliances in the order the LoadProfileGenerator wrote them; empty if it wrote none.
    flexibility_events: List[LpgFlexibilityEvent]
