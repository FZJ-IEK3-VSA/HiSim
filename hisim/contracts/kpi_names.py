"""The names of KPIs that one part of HiSim publishes and another looks up, each spelled once.

A KPI is found by its name. A name spelled a second time by its reader finds nothing as soon as the two differ, and
the value is then missing without a word.
"""

from __future__ import annotations

from typing import ClassVar


class ComfortKpiNames:
    """The names of the building's KPIs about rooms too cold or too hot, and the limits its comfort KPIs count from.

    ``Building`` publishes them; the energy flow figure and the overview charts read them. Example: the figure asks the
    KPIs of a run for :attr:`UNDERHEATING_DEGREE_HOURS` of a building and compares the value with its plausibility range.
    """

    #: How far below its heating setpoint the room has to be before an hour counts as cold. It keeps the ripple of an
    #: on/off controller, a few tenths of a kelvin, out of the sum. A changed limit renames its KPI with it.
    UNDERHEATING_TOLERANCE_IN_KELVIN: ClassVar[float] = 1.0
    #: The indoor air temperature above which an hour counts as overheating, in °C: the limit of DIN 4108-2's summer
    #: climate region B, independent of any cooling setpoint.
    OVERHEATING_THRESHOLD_IN_CELSIUS: ClassVar[float] = 26.0
    #: The degree-hours the room air spends below the heating set temperature less the tolerance, in K·h.
    UNDERHEATING_DEGREE_HOURS: ClassVar[str] = (
        f"Degree-hours of building indoor air temperature more than {UNDERHEATING_TOLERANCE_IN_KELVIN:.1f} K below its heating set temperature"
    )
    #: The degree-hours the room air spends above the overheating limit, in K·h.
    OVERHEATING_DEGREE_HOURS: ClassVar[str] = f"Degree-hours of building indoor air temperature above {OVERHEATING_THRESHOLD_IN_CELSIUS:.1f} Celsius"
    #: The lowest room air temperature of the run, in °C.
    MINIMUM_INDOOR_AIR_TEMPERATURE: ClassVar[str] = "Minimum building indoor air temperature reached"


class BatteryKpiNames:
    """The names of the KPIs about home batteries, all in kWh.

    ``Battery`` publishes all four for itself. ``KpiPreparation`` publishes the first three once more under the same names as
    the totals of the building, without a source; a reader says which it means. Example:
    ``finder.value(name=BatteryKpiNames.LOSSES, derived=True)`` is the total of a building with two batteries, and
    ``finder.value(name=BatteryKpiNames.LOSSES, source="Battery1")`` the part of one.
    """

    #: The AC energy charged, without the standby draw.
    CHARGING_ENERGY: ClassVar[str] = "Battery charging energy"
    #: The AC energy discharged.
    DISCHARGING_ENERGY: ClassVar[str] = "Battery discharging energy"
    #: The energy charged less the energy discharged and the increase of the stored energy, without the standby draw.
    LOSSES: ClassVar[str] = "Battery losses"
    #: The AC energy drawn while the battery idles.
    STANDBY_ENERGY: ClassVar[str] = "Battery standby energy"


class PhotovoltaicKpiNames:
    """The name of the KPI about photovoltaic arrays, in kWh.

    ``PVSystem`` publishes it for its array under the tag "Rooftop PV" and ``KpiPreparation`` as the total of the building
    under "General", without a source; a reader says which it means, as with :class:`BatteryKpiNames`.
    """

    #: The AC electricity generated. What an inverter draws at night is consumption and not subtracted.
    PRODUCTION: ClassVar[str] = "PV production"


class ElectricityRateKpiNames:
    """The names of a building's KPIs about its own electricity, both in %.

    ``KpiPreparation`` publishes them; the energy flow figure reads both, the RenoVisor result the second. Example: the caption
    of the figure asks the KPIs of a run for :attr:`SELF_SUFFICIENCY_RATE` and prints "self-sufficiency 70.0 %".
    """

    #: The self-consumed electricity per electricity produced.
    SELF_CONSUMPTION_RATE: ClassVar[str] = "Self-consumption rate of electricity"
    #: The part of the electricity consumption, battery losses included, that is not bought from the grid.
    SELF_SUFFICIENCY_RATE: ClassVar[str] = "Self-sufficiency rate according to solar htw berlin"
