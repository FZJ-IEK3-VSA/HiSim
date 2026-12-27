"""The names of KPIs that a component publishes and post-processing looks up, each spelled once.

A KPI is found by its name. A name spelled a second time by its reader finds nothing as soon as the two differ, and
the value is then missing without a word.
"""

from __future__ import annotations

from typing import ClassVar


class ComfortKpiNames:
    """The names of the building's KPIs about cold rooms.

    ``Building`` publishes them and the energy flow figure reads them. Example: the figure asks the KPIs of a run for
    :attr:`UNDERHEATING_DEGREE_HOURS` of a building and compares the value with its plausibility range.
    """

    #: How far below its heating setpoint the room has to be before an hour counts as cold. It keeps the ripple of an
    #: on/off controller, a few tenths of a kelvin, out of the sum. A changed limit renames its KPI with it.
    UNDERHEATING_TOLERANCE_IN_KELVIN: ClassVar[float] = 1.0
    #: The degree-hours the room air spends below the heating set temperature less the tolerance, in K·h.
    UNDERHEATING_DEGREE_HOURS: ClassVar[str] = (
        f"Degree-hours of building indoor air temperature more than {UNDERHEATING_TOLERANCE_IN_KELVIN:.1f} K below its heating set temperature"
    )
    #: The lowest room air temperature of the run, in °C.
    MINIMUM_INDOOR_AIR_TEMPERATURE: ClassVar[str] = "Minimum building indoor air temperature reached"
