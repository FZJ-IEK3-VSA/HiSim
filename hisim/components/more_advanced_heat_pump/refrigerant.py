"""Refrigerant-dependent compressor space-heating supply temperature limits for residential heat pumps.

:class:`HeatPumpRefrigerant` enumerates the vapour-compression refrigerants encountered in European residential
air/water and brine/water heat pumps, each mapped to a sourced datasheet maximum compressor space-heating flow
temperature (:attr:`SpaceHeatingSupplyLimit.BY_REFRIGERANT_IN_CELSIUS`), and maps an installation year to the dominant
market refrigerant of that vintage (:meth:`HeatPumpRefrigerant.for_installation_year`).
"""

import math
from enum import Enum, unique
from types import MappingProxyType
from typing import ClassVar, Mapping, Optional, Union


class RefrigerantTransitionYear:
    """The installation years from which a refrigerant is the typical one of a new residential heat pump."""

    #: Year boundaries for inferring an existing European residential heat pump's refrigerant when only its
    #: installation year is known (used by RenoVisor; EU F-gas Regulation 517/2014 phased down R410A in 2018-2020,
    #: R32 led the 2019-2022 transition, and R290 became the mainstream residential new-install standard from 2023).
    R32: ClassVar[int] = 2019
    R290: ClassVar[int] = 2023


@unique
class HeatPumpRefrigerant(str, Enum):
    """Working fluid of a heat pump's vapour-compression cycle, naming its sourced compressor supply limit.

    Every member carries its ASHRAE refrigerant designation as its value so that a serialized energy-system
    configuration spells it out verbatim (e.g. ``"R290"``, ``"R32"``, ``"R410A"``).
    """

    #: Natural refrigerant propane (R290, GWP <= 3): modern residential high-temperature air/water monoblocks.
    R290 = "R290"
    #: Hydrofluorocarbon difluoromethane (R32, GWP 675): mid-transition residential split and monoblock units.
    R32 = "R32"
    #: Legacy HFC blend (R410A, GWP 2088): pre-2019 residential air/water and brine/water units.
    R410A = "R410A"
    #: Legacy zeotropic HFC blend (R407C, GWP 1774): early residential subcritical heat pumps.
    R407C = "R407C"
    #: Natural refrigerant carbon dioxide (R744, GWP 1): transcritical high-temperature gas-cooler heat pumps.
    R744 = "R744"

    @classmethod
    def default_maximal_space_heating_supply_temperature_in_celsius(
        cls, refrigerant: Optional[Union["HeatPumpRefrigerant", str]]
    ) -> float:
        """Return the sourced compressor space-heating supply limit for ``refrigerant``, or 75 °C when unset.

        Args:
            refrigerant: A :class:`HeatPumpRefrigerant`, its string code (e.g. ``"R32"``), or ``None``.

        Returns:
            The sourced compressor maximal space-heating supply temperature, in °C.

        Raises:
            ValueError: If a non-``None`` value is not a known :class:`HeatPumpRefrigerant`.
        """
        if refrigerant is None:
            return SpaceHeatingSupplyLimit.OF_AN_UNSTATED_REFRIGERANT_IN_CELSIUS
        member = refrigerant if isinstance(refrigerant, cls) else cls(refrigerant)
        return SpaceHeatingSupplyLimit.BY_REFRIGERANT_IN_CELSIUS[member]

    @classmethod
    def for_installation_year(cls, installation_year: Optional[int]) -> "HeatPumpRefrigerant":
        """Return the typical European residential heat pump refrigerant for an installation year.

        Unstated year or 2023 onward maps to ``R290`` (75 °C), 2019–2022 to ``R32`` (60 °C), and before 2019 to
        ``R410A`` (55 °C).

        Args:
            installation_year: Calendar year the unit was installed, or ``None`` for a new / unstated unit.

        Returns:
            The inferred :class:`HeatPumpRefrigerant`.
        """
        if installation_year is None or installation_year >= RefrigerantTransitionYear.R290:
            return cls.R290
        if installation_year >= RefrigerantTransitionYear.R32:
            return cls.R32
        return cls.R410A


class SpaceHeatingSupplyLimit:
    """The highest space-heating supply a compressor reaches, by refrigerant, and the range a stated one must lie in."""

    #: Highest room set point treated as plausible, in °C: the space-heating supply must lie strictly above it so the
    #: compressor can lift the circuit above room temperature (building overheating threshold / RenoVisor max room set).
    LOWER_BOUND_IN_CELSIUS: ClassVar[float] = 26.0
    #: Highest physically plausible space-heating supply temperature, in °C: the configuration refuses values above it.
    UPPER_BOUND_IN_CELSIUS: ClassVar[float] = 90.0

    #: Default compressor maximal space-heating supply temperature when ``refrigerant`` is unset, in °C: the upper end
    #: of residential propane (R290) air/water datasheets, preserving existing shipped twins unchanged.
    OF_AN_UNSTATED_REFRIGERANT_IN_CELSIUS: ClassVar[float] = 75.0

    #: Sourced manufacturer datasheet compressor space-heating flow temperature limits by refrigerant, in °C.
    #:
    #: Sources:
    #: - R290 (75.0 °C): Vaillant aroTHERM plus VWL 35/6–125/6 A datasheet (75 °C max compressor heating flow);
    #:   Bosch Compress 5800i AW / Buderus Logatherm WLW186i AR datasheet (75 °C); Panasonic Aquarea L Generation
    #:   datasheet (75 °C); Viessmann Vitocal 250-A datasheet (70 °C down to -10 °C).
    #: - R32 (60.0 °C): Viessmann Vitocal 200-S (R32 E/D-Series) datasheet (60 °C max compressor flow);
    #:   Daikin Altherma 3 R/M 4–8 kW R32 datasheet (60 °C down to -7 °C ambient); Panasonic Aquarea J/K Generation
    #:   R32 technical data (60 °C normal max outlet water temperature; 65 °C restricted to mild >= +5 °C ambient).
    #: - R410A (55.0 °C): Vaillant aroTHERM Split VWL ..5/5 AS (R410A) ErP/technical datasheet (55 °C pure heat-pump
    #:   heating flow); Daikin Altherma LT R410A (ERLQ/EKHBH) datasheet (55 °C without backup heater); legacy early
    #:   Viessmann Vitocal 200-S R410A (55 °C).
    #: - R407C (55.0 °C): subcritical HFC zeotropic blend (critical temperature 86.7 °C); legacy residential R407C
    #:   heat pump datasheets cap continuous compressor flow at 55 °C.
    #: - R744 (85.0 °C): transcritical CO2 gas-cooler cycle; residential/commercial R744 heat pump datasheets deliver
    #:   80–90 °C space-heating/DHW flow temperatures.
    BY_REFRIGERANT_IN_CELSIUS: ClassVar[Mapping[HeatPumpRefrigerant, float]] = MappingProxyType(
        {
            HeatPumpRefrigerant.R290: 75.0,
            HeatPumpRefrigerant.R32: 60.0,
            HeatPumpRefrigerant.R410A: 55.0,
            HeatPumpRefrigerant.R407C: 55.0,
            HeatPumpRefrigerant.R744: 85.0,
        }
    )

    @staticmethod
    def require_valid(maximal_space_heating_supply_temperature_in_celsius: float) -> float:
        """Return a finite maximal space-heating supply temperature in (26, 90] °C, refusing anything else.

        Below the lower bound the compressor could not lift the circuit above a plausible room temperature; above the upper
        one the capacity and COP laws would extrapolate to temperatures no such heat pump reaches. For example, 75.0 is
        accepted, and 26.0, 90.1, NaN and infinity are refused.

        Args:
            maximal_space_heating_supply_temperature_in_celsius: The configured maximal space-heating supply
                temperature, in °C.

        Returns:
            The value, in °C, unchanged.

        Raises:
            ValueError: If the value is not finite, at or below 26 °C, or above 90 °C.
        """
        lower_bound = SpaceHeatingSupplyLimit.LOWER_BOUND_IN_CELSIUS
        upper_bound = SpaceHeatingSupplyLimit.UPPER_BOUND_IN_CELSIUS
        if not (
            math.isfinite(maximal_space_heating_supply_temperature_in_celsius)
            and lower_bound < maximal_space_heating_supply_temperature_in_celsius <= upper_bound
        ):
            raise ValueError(
                "The heat pump's maximal_space_heating_supply_temperature_in_celsius must be a finite temperature "
                f"above {lower_bound:g} °C and at most {upper_bound:g} °C, got "
                f"{maximal_space_heating_supply_temperature_in_celsius!r} °C."
            )
        return maximal_space_heating_supply_temperature_in_celsius
