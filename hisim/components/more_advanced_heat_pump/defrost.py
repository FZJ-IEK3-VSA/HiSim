"""Frost on an air/water heat pump's evaporator and the reverse cycle that melts it.

The air/water machine loses capacity and COP while frost blocks its evaporator, and a reverse-cycle defrost takes the
melt heat out of the water circuit. At steps of at most 600 s one ice mass grows on the coil and a discrete defrost
event melts it (Zanetti et al. 2025, Building Simulation 2025, doi:10.26868/25222708.2025.1497; the ice-mass approach
of AixLib, Wüllhorst et al. 2021, doi:10.3384/ecp21181561). Above 600 s a single step cannot resolve an event, so the
EnergyPlus/DOE-2 defrost time fraction averages it (EnergyPlus Engineering Reference, DX heating coil defrost).

Both modes read the same outdoor air state: the relative humidity in %, the air temperature in °C and the station
pressure in Pa give the air's humidity ratio, and the difference to saturation at the coil temperature in kg/kg drives
frosting. There is no fixed fallback humidity: dry air (0 % relative humidity) gives no frost and is how a test gets a
defrost-free reference.

:class:`AirSourceDefrost` is a stateless subcomponent: it holds the sourced constants and the pure laws.
:class:`DefrostState` is the ice mass and the running defrost event a component saves and restores between steps.
:class:`DefrostContribution` is what one step of defrosting adds to the heat pump's ports.
"""

import math
from typing import ClassVar, NamedTuple, Tuple

from hisim import hydronics
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpOperation
from hisim.subcomponents.base import Subcomponent


class DefrostState(NamedTuple):
    """The ice on the evaporator and the reverse-cycle event that is melting it, at the start of a step.

    ``ice_mass_in_kilogram`` grows while the coil frosts and is 0 again when the event ends. An ongoing event carries
    the remaining defrost time in s and the heat in J its outdoor coil needs over the whole event, so a step that
    covers only part of an event draws only that part. For example, an event of 180 s with 994.6 kJ of coil heat left
    for 60 s draws 331.5 kJ of it in that step.
    """

    #: Ice on the evaporator, in kg, from 0 to the machine's threshold ice mass.
    ice_mass_in_kilogram: float = 0.0
    #: Time left of the running reverse-cycle defrost, in s; 0 while the machine is not defrosting.
    remaining_defrost_time_in_seconds: float = 0.0
    #: Heat the outdoor coil needs to melt the whole event's ice, in J; 0 without an event.
    event_coil_heat_in_joule: float = 0.0

    @classmethod
    def idle(cls) -> "DefrostState":
        """Return a clean coil that is not defrosting."""
        return _IDLE_DEFROST_STATE

    @property
    def defrosts(self) -> bool:
        """Whether a reverse-cycle defrost is running."""
        return self.remaining_defrost_time_in_seconds > 0.0


_IDLE_DEFROST_STATE: DefrostState = DefrostState()


class DefrostContribution(NamedTuple):
    """What one step of defrosting adds to the heat pump's ports and state.

    ``share_of_step`` is the fraction of the step the reverse cycle runs in, and ``heating_scale`` is the factor that
    scales the defrost-free heating operation (``1 - share_of_step`` in fine mode, ``1 - fraction`` in coarse mode so
    a part-load operation is not scaled twice). The two powers are averages over the whole step in W.
    ``duration_in_seconds`` is the defrost time inside this step, and ``events`` counts the events that started in it.
    """

    share_of_step: float
    heat_drawn_from_circuit_in_watt: float
    electrical_power_in_watt: float
    duration_in_seconds: float
    events: int
    heating_scale: float

    @classmethod
    def none(cls) -> "DefrostContribution":
        """Return a step that does not defrost."""
        return _NO_DEFROST


_NO_DEFROST: DefrostContribution = DefrostContribution(
    share_of_step=0.0,
    heat_drawn_from_circuit_in_watt=0.0,
    electrical_power_in_watt=0.0,
    duration_in_seconds=0.0,
    events=0,
    heating_scale=1.0,
)


class DefrostAir(NamedTuple):
    """The outdoor air state one step of an air-source heat pump reads."""

    outdoor_temperature_in_celsius: float
    relative_humidity_in_percent: float
    pressure_in_pascal: float


class AirSourceDefrost(Subcomponent):
    """The sourced laws of evaporator frosting and reverse-cycle defrosting of an air/water heat pump.

    A step of at most 600 s resolves an event: ice grows in proportion to the humidity-ratio difference between the
    air and saturation at the coil and to the evaporator's heat flow, and at the threshold mass the machine reverses
    its cycle for :attr:`DEFROST_DURATION_IN_SECONDS`. A longer step uses the defrost time fraction instead. Both
    modes take the same heat from the water circuit and reject it, with the compressor's electricity, at the outdoor
    coil; only the fraction of the step they run in differs.

    The two calibration constants, :attr:`ICE_GROWTH_COEFFICIENT_IN_KILOGRAM_PER_JOULE` and
    :attr:`DEFROST_TIME_FRACTION_SCALE`, are fitted to the two targets of the heat-pump model rework (COP at A2 and
    84 % relative humidity at 0.90 of the defrost-free COP, and 4 to 7 % defrost heat on a German test reference
    year). ``scripts/fit_heat_pump_defrost.py`` reproduces the fit; the rating and its SCOP calibration never include
    defrost.
    """

    #: EnergyPlus's evaporator coil temperature, in °C: ``T_coil = 0.82 T_out - 8.589`` (EnergyPlus Engineering
    #: Reference, DX heating coil defrost). At 2 °C outside the coil is at -6.949 °C.
    COIL_TEMPERATURE_SLOPE_DIMENSIONLESS: ClassVar[float] = 0.82
    COIL_TEMPERATURE_OFFSET_IN_CELSIUS: ClassVar[float] = -8.589

    #: Magnus's saturation vapour pressure of water in Pa, ``610.94 exp(17.625 T / (T + 243.04))`` with T in °C
    #: (Alduchov and Eskridge 1996, doi:10.1175/1520-0450(1996)035<0601:IMFAOS>2.0.CO;2; the coefficients ASHRAE
    #: Fundamentals uses over water). At 0 °C it gives 610.94 Pa.
    MAGNUS_PRESSURE_IN_PASCAL: ClassVar[float] = 610.94
    MAGNUS_SLOPE_DIMENSIONLESS: ClassVar[float] = 17.625
    MAGNUS_OFFSET_IN_CELSIUS: ClassVar[float] = 243.04

    #: The molecular mass ratio of water vapour to dry air, dimensionless: the humidity ratio is
    #: ``0.622 p_v / (p - p_v)`` (ASHRAE Fundamentals, psychrometrics).
    WATER_VAPOUR_MASS_RATIO_DIMENSIONLESS: ClassVar[float] = 0.622

    #: Above this outdoor temperature the EnergyPlus/DOE-2 defrost model is off, in °C (EnergyPlus Engineering
    #: Reference, DX heating coil defrost: 5 °C). Both modes use it, so the 60 s and the 900 s model frost in the
    #: same weather.
    MAXIMUM_DEFROST_OUTDOOR_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 5.0

    #: The EnergyPlus/DOE-2 defrost time fraction constant, in kg/kg (Engineering Reference, DX heating coil
    #: defrost): ``f = 1 / (1 + 0.01446 / dw)``. EnergyPlus's constant 0.917 capacity derate is deliberately not used:
    #: the fraction itself already reduces the delivered heat (owner decision 3 of 2026-10-21).
    ENERGY_PLUS_DEFROST_CONSTANT_IN_KG_PER_KG: ClassVar[float] = 0.01446

    #: The scale on the defrost time fraction, dimensionless. Fitted to the A2/84 % COP multiplier of 0.90 and the
    #: 4 to 7 % seasonal defrost heat share on the German TRY of Aachen (``scripts/fit_heat_pump_defrost.py``).
    DEFROST_TIME_FRACTION_SCALE: ClassVar[float] = 1.0275

    #: Ice mass per kW of rated thermal power at which an air/water machine starts a reverse cycle, in kg/kW.
    #: Scaling the evaporator's frost threshold linearly with rated capacity keeps defrost duty, COP loss and
    #: 60 s / 900 s agreement invariant across machine sizes (0.25 kg/kW gives 2.0 kg for an 8 kW unit; residential
    #: evaporators hold about 0.5 to 2 kg of frost at defrost initiation, Zanetti et al. 2025; AixLib).
    ICE_MASS_THRESHOLD_PER_KILOWATT_IN_KILOGRAM: ClassVar[float] = 0.25

    #: Threshold ice mass of the 8 kW reference machine, in kg (``0.25 kg/kW * 8 kW = 2.0 kg``).
    ICE_MASS_THRESHOLD_IN_KILOGRAM: ClassVar[float] = 2.0

    #: Capacity and COP loss at the threshold ice mass, as a share of the defrost-free values, dimensionless.
    #: Frost blocks the air flow through the coil; a linear loss in ice mass is AixLib's ice-mass approach.
    MAXIMUM_FROST_DERATE_DIMENSIONLESS: ClassVar[float] = 0.02

    #: Ice grown per joule of evaporator heat and per kg/kg of humidity-ratio difference, in kg/J. Fitted to the A2/84 %
    #: COP multiplier of 0.90 +/- 0.02 and the 4 to 7 % seasonal defrost heat share on the German TRY of Aachen
    #: (``scripts/fit_heat_pump_defrost.py``).
    ICE_GROWTH_COEFFICIENT_IN_KILOGRAM_PER_JOULE: ClassVar[float] = 1.3556e-4

    #: The machine's rated evaporator heat flow as a share of its rated thermal power, dimensionless. The Carnot-
    #: efficiency COP of 3.71 at the A2/W35 calibration point gives ``1 - 1/3.71 = 0.73``. The air-side frost growth
    #: follows the machine's size, not the compressor's modulation: a unit that runs at part load still passes the same
    #: air over its evaporator. Without this the 60 s model would frost at part load and the 900 s model would not,
    #: and the two step lengths would disagree over a year (owner decision 14 of 2026-11-07).
    RATED_EVAPORATOR_HEAT_SHARE_OF_THERMAL_POWER: ClassVar[float] = 0.73

    #: Length of one reverse-cycle defrost, in s. Residential air/water units run 2 to 6 min (Nordsyn 2019,
    #: "Heat pumps in humid Nordic climates", TemaNord 2019:502, doi:10.6027/TN2019-502; Zanetti et al. 2025).
    DEFROST_DURATION_IN_SECONDS: ClassVar[float] = 180.0

    #: Latent heat of fusion of water ice at 0 °C, in J/kg (ASHRAE Fundamentals).
    LATENT_HEAT_OF_FUSION_IN_JOULE_PER_KILOGRAM: ClassVar[float] = 333500.0
    #: Specific heat of ice, in J/(kg K) (ASHRAE Fundamentals); the sensible heat warms the ice from the coil
    #: temperature to 0 °C.
    SPECIFIC_HEAT_OF_ICE_IN_JOULE_PER_KILOGRAM_PER_KELVIN: ClassVar[float] = 2100.0
    #: Share of the outdoor coil's heat that melts ice, dimensionless; the rest warms the coil and the ambient air
    #: (Zanetti et al. 2025 report 0.6 to 0.8).
    DEFROST_EFFICIENCY_DIMENSIONLESS: ClassVar[float] = 0.7

    #: Coefficient of performance of the reversed cycle heating the outdoor coil from the water circuit,
    #: dimensionless. The coil gets ``Q_water + W``, so the water gives ``Q_coil (1 - 1/COP)`` and the compressor
    #: ``Q_coil / COP``. The reversed cycle lifts heat from about 35 °C water to a coil around -7 °C, a
    #: lift of about 42 K at which EN 14511 cooling EER tables give 3 to 5; 4 is their middle.
    DEFROST_REVERSE_CYCLE_COP: ClassVar[float] = 4.0

    @classmethod
    def ice_mass_threshold_in_kilogram(cls, rated_thermal_power_in_watt: float) -> float:
        """Return the evaporator frost threshold of a machine of a given rated thermal power, in kg.

        Scales linearly with rated capacity (:attr:`ICE_MASS_THRESHOLD_PER_KILOWATT_IN_KILOGRAM`), so an 8 kW unit
        defrosts at 2.0 kg and a 16 kW unit at 4.0 kg.

        Args:
            rated_thermal_power_in_watt: The machine's rated thermal output, in W, above 0.

        Returns:
            The threshold ice mass, in kg, above 0.

        Raises:
            ValueError: If the rated thermal power is not positive.
        """
        if not rated_thermal_power_in_watt > 0.0:
            raise ValueError(
                f"A heat pump's rated thermal power is above 0 W, got {rated_thermal_power_in_watt!r} W."
            )
        return cls.ICE_MASS_THRESHOLD_PER_KILOWATT_IN_KILOGRAM * rated_thermal_power_in_watt / 1000.0

    @classmethod
    def coil_temperature_in_celsius(cls, outdoor_temperature_in_celsius: float) -> float:
        """Return the evaporator coil temperature of an air-source heat pump at an outdoor temperature, in °C.

        EnergyPlus's correlation is ``0.82 T_out - 8.589``. For example, 2 °C outside gives -6.949 °C, so the coil
        frosts while the air is still well above freezing.

        Args:
            outdoor_temperature_in_celsius: The outdoor air temperature, in °C.

        Returns:
            The coil temperature, in °C.
        """
        return cls.COIL_TEMPERATURE_SLOPE_DIMENSIONLESS * outdoor_temperature_in_celsius + cls.COIL_TEMPERATURE_OFFSET_IN_CELSIUS

    @classmethod
    def saturation_vapour_pressure_in_pascal(cls, temperature_in_celsius: float) -> float:
        """Return the saturation vapour pressure of water at a temperature, in Pa.

        Magnus's formula over water, ``610.94 exp(17.625 T / (T + 243.04))``. For example, 0 °C gives 610.94 Pa and
        2 °C gives 705.8 Pa.

        Args:
            temperature_in_celsius: The temperature, in °C.

        Returns:
            The saturation pressure, in Pa.

        Raises:
            ValueError: If the temperature is at or below the formula's pole at -243.04 °C.
        """
        if temperature_in_celsius <= -cls.MAGNUS_OFFSET_IN_CELSIUS:
            raise ValueError(f"Magnus's saturation pressure needs a temperature above -243.04 °C, got {temperature_in_celsius!r} °C.")
        return cls.MAGNUS_PRESSURE_IN_PASCAL * math.exp(
            cls.MAGNUS_SLOPE_DIMENSIONLESS * temperature_in_celsius / (cls.MAGNUS_OFFSET_IN_CELSIUS + temperature_in_celsius)
        )

    @classmethod
    def humidity_ratio_in_kg_per_kg(
        cls, *, relative_humidity_in_percent: float, temperature_in_celsius: float, pressure_in_pascal: float
    ) -> float:
        """Return the mass of water vapour per mass of dry air of moist air, in kg/kg.

        The vapour pressure is the relative humidity times the saturation pressure at the air temperature, and the
        humidity ratio is ``0.622 p_v / (p - p_v)``. For example, air at 2 °C, 84 % relative humidity and 101325 Pa
        holds 0.00366 kg/kg.

        Args:
            relative_humidity_in_percent: Relative humidity in %, from 0 (dry air) to 100 (saturated air).
            temperature_in_celsius: The air temperature, in °C.
            pressure_in_pascal: The station pressure, in Pa.

        Returns:
            The humidity ratio, in kg/kg, 0 or more.

        Raises:
            ValueError: If the humidity is outside 0 to 100 %, the pressure is not positive, or the vapour pressure
                reaches the station pressure.
        """
        if not 0.0 <= relative_humidity_in_percent <= 100.0:
            raise ValueError(f"A relative humidity lies from 0 to 100 %, got {relative_humidity_in_percent!r} %.")
        if not pressure_in_pascal > 0.0:
            raise ValueError(f"A station pressure is positive, got {pressure_in_pascal!r} Pa.")
        vapour_pressure_in_pascal = (
            relative_humidity_in_percent / 100.0 * cls.saturation_vapour_pressure_in_pascal(temperature_in_celsius)
        )
        if vapour_pressure_in_pascal >= pressure_in_pascal:
            raise ValueError(
                f"The vapour pressure {vapour_pressure_in_pascal!r} Pa reached the station pressure {pressure_in_pascal!r} Pa "
                f"at {temperature_in_celsius!r} °C and {relative_humidity_in_percent!r} % relative humidity."
            )
        return cls.WATER_VAPOUR_MASS_RATIO_DIMENSIONLESS * vapour_pressure_in_pascal / (pressure_in_pascal - vapour_pressure_in_pascal)

    @classmethod
    def dew_point_temperature_in_celsius(cls, *, relative_humidity_in_percent: float, temperature_in_celsius: float) -> float:
        """Return the dew point of moist air, the temperature at which its vapour saturates, in °C.

        The inverse of Magnus's formula. For example, air at 2 °C and 84 % relative humidity has a dew point of
        -0.42 °C. Dry air has no dew point and is refused.

        Args:
            relative_humidity_in_percent: Relative humidity in %, above 0 and at most 100.
            temperature_in_celsius: The air temperature, in °C.

        Returns:
            The dew point, in °C.

        Raises:
            ValueError: If the relative humidity is 0 % or outside 0 to 100 %.
        """
        if not 0.0 < relative_humidity_in_percent <= 100.0:
            raise ValueError(f"A dew point needs a relative humidity above 0 and at most 100 %, got {relative_humidity_in_percent!r} %.")
        gamma = math.log(relative_humidity_in_percent / 100.0) + cls.MAGNUS_SLOPE_DIMENSIONLESS * temperature_in_celsius / (
            cls.MAGNUS_OFFSET_IN_CELSIUS + temperature_in_celsius
        )
        return cls.MAGNUS_OFFSET_IN_CELSIUS * gamma / (cls.MAGNUS_SLOPE_DIMENSIONLESS - gamma)

    @classmethod
    def humidity_ratio_difference_in_kg_per_kg(cls, air: DefrostAir) -> float:
        """Return the air's humidity ratio minus saturation at the coil, in kg/kg, where frost can grow.

        Frost grows only below 5 °C outdoor, with a coil below 0 °C and below the air's dew point; every other step
        gives 0. The difference is at least 0. For example, 2 °C at 84 % relative humidity and 101325 Pa gives
        about 0.00142 kg/kg; dry air gives 0.

        Args:
            air: The outdoor air state.

        Returns:
            The humidity-ratio difference, in kg/kg, 0 or more.

        Raises:
            ValueError: If the relative humidity lies outside 0 to 100 %.
        """
        if not 0.0 <= air.relative_humidity_in_percent <= 100.0:
            raise ValueError(f"A relative humidity lies from 0 to 100 %, got {air.relative_humidity_in_percent!r} %.")
        coil_temperature_in_celsius = cls.coil_temperature_in_celsius(air.outdoor_temperature_in_celsius)
        if air.relative_humidity_in_percent == 0.0 or air.outdoor_temperature_in_celsius >= cls.MAXIMUM_DEFROST_OUTDOOR_TEMPERATURE_IN_CELSIUS:
            return 0.0
        if coil_temperature_in_celsius >= 0.0:
            return 0.0
        if coil_temperature_in_celsius >= cls.dew_point_temperature_in_celsius(
            relative_humidity_in_percent=air.relative_humidity_in_percent,
            temperature_in_celsius=air.outdoor_temperature_in_celsius,
        ):
            return 0.0
        air_ratio = cls.humidity_ratio_in_kg_per_kg(
            relative_humidity_in_percent=air.relative_humidity_in_percent,
            temperature_in_celsius=air.outdoor_temperature_in_celsius,
            pressure_in_pascal=air.pressure_in_pascal,
        )
        saturated_at_coil = cls.humidity_ratio_in_kg_per_kg(
            relative_humidity_in_percent=100.0,
            temperature_in_celsius=coil_temperature_in_celsius,
            pressure_in_pascal=air.pressure_in_pascal,
        )
        return max(air_ratio - saturated_at_coil, 0.0)

    @classmethod
    def capacity_and_cop_factor(
        cls,
        ice_mass_in_kilogram: float,
        *,
        ice_mass_threshold_in_kilogram: float = ICE_MASS_THRESHOLD_IN_KILOGRAM,
    ) -> float:
        """Return the share of defrost-free capacity and COP the frosted evaporator still has, dimensionless.

        The loss grows linearly with the ice mass, to :attr:`MAXIMUM_FROST_DERATE_DIMENSIONLESS` at the threshold.
        For example, one quarter of the threshold ice gives 0.995.

        Args:
            ice_mass_in_kilogram: Ice on the coil, in kg, 0 or more.
            ice_mass_threshold_in_kilogram: Ice mass at defrost initiation, in kg, above 0.

        Returns:
            The factor, from 0.98 to 1.

        Raises:
            ValueError: If the ice mass is negative or the threshold is not positive.
        """
        if ice_mass_in_kilogram < 0.0:
            raise ValueError(f"An ice mass is a mass of 0 kg or more, got {ice_mass_in_kilogram!r} kg.")
        if ice_mass_threshold_in_kilogram <= 0.0:
            raise ValueError(
                f"An ice-mass threshold is above 0 kg, got {ice_mass_threshold_in_kilogram!r} kg."
            )
        share_of_threshold = min(ice_mass_in_kilogram / ice_mass_threshold_in_kilogram, 1.0)
        return 1.0 - cls.MAXIMUM_FROST_DERATE_DIMENSIONLESS * share_of_threshold

    @classmethod
    def ice_growth_in_kilogram(
        cls, *, humidity_ratio_difference_in_kg_per_kg: float, evaporator_heat_in_watt: float, duration_in_seconds: float
    ) -> float:
        """Return the ice grown on the evaporator in one step, in kg.

        The mass is proportional to the humidity-ratio difference between the air and saturation at the coil, and to
        the heat the evaporator takes from the air, ``k dw Q_evap dt``. For example, 0.00142 kg/kg, 5840 W of
        evaporator heat and 60 s grow 0.067 kg at the fitted coefficient.

        Args:
            humidity_ratio_difference_in_kg_per_kg: The air's humidity ratio minus saturation at the coil, in kg/kg.
            evaporator_heat_in_watt: Heat taken from the outdoor air, in W, 0 or more.
            duration_in_seconds: The step length, in s, above 0.

        Returns:
            The ice grown, in kg, 0 or more.

        Raises:
            ValueError: If the difference or the evaporator heat is negative, or the duration is not positive.
        """
        if humidity_ratio_difference_in_kg_per_kg < 0.0 or evaporator_heat_in_watt < 0.0:
            raise ValueError(
                f"Ice growth needs a humidity-ratio difference and an evaporator heat of 0 or more, got "
                f"{humidity_ratio_difference_in_kg_per_kg!r} kg/kg and {evaporator_heat_in_watt!r} W."
            )
        if not duration_in_seconds > 0.0:
            raise ValueError(f"Ice growth needs a step length above 0 s, got {duration_in_seconds!r} s.")
        return cls.ICE_GROWTH_COEFFICIENT_IN_KILOGRAM_PER_JOULE * humidity_ratio_difference_in_kg_per_kg * evaporator_heat_in_watt * duration_in_seconds

    @classmethod
    def defrost_time_fraction(cls, *, humidity_ratio_difference_in_kg_per_kg: float, outdoor_temperature_in_celsius: float) -> float:
        """Return the share of a coarse step the machine spends defrosting, dimensionless.

        The EnergyPlus/DOE-2 fraction is ``1 / (1 + 0.01446 / dw)``, scaled by the fitted
        :attr:`DEFROST_TIME_FRACTION_SCALE`; at or above 5 °C outdoor, or with no humidity-ratio difference, it is 0.
        For example, dw = 0.00142 kg/kg at 2 °C gives 0.0918, and dw = 0.01446 kg/kg gives 0.5138.

        Args:
            humidity_ratio_difference_in_kg_per_kg: The air's humidity ratio minus saturation at the coil, in kg/kg.
            outdoor_temperature_in_celsius: The outdoor air temperature, in °C.

        Returns:
            The defrost time fraction, from 0 to 1.

        Raises:
            ValueError: If the humidity-ratio difference is negative.
        """
        if humidity_ratio_difference_in_kg_per_kg < 0.0:
            raise ValueError(f"A humidity-ratio difference is 0 or more, got {humidity_ratio_difference_in_kg_per_kg!r} kg/kg.")
        if outdoor_temperature_in_celsius >= cls.MAXIMUM_DEFROST_OUTDOOR_TEMPERATURE_IN_CELSIUS or humidity_ratio_difference_in_kg_per_kg == 0.0:
            return 0.0
        fraction = cls.DEFROST_TIME_FRACTION_SCALE / (
            1.0 + cls.ENERGY_PLUS_DEFROST_CONSTANT_IN_KG_PER_KG / humidity_ratio_difference_in_kg_per_kg
        )
        return min(max(fraction, 0.0), 1.0)

    @classmethod
    def melt_heat_in_joule(cls, *, ice_mass_in_kilogram: float, coil_temperature_in_celsius: float) -> float:
        """Return the heat the outdoor coil needs to melt an ice mass, in J.

        The ice needs its latent heat of fusion plus the sensible heat from the coil temperature to 0 °C, divided by
        the defrost efficiency. For example, 2 kg at -6.949 °C need about 994.6 kJ at an efficiency of 0.7.

        Args:
            ice_mass_in_kilogram: Ice on the coil, in kg, 0 or more.
            coil_temperature_in_celsius: The coil temperature, in °C, below 0.

        Returns:
            The coil heat, in J, 0 or more.

        Raises:
            ValueError: If the ice mass is negative or the coil temperature is not below 0 °C.
        """
        if ice_mass_in_kilogram < 0.0:
            raise ValueError(f"An ice mass is 0 kg or more, got {ice_mass_in_kilogram!r} kg.")
        if coil_temperature_in_celsius >= 0.0:
            raise ValueError(f"Melting ice needs a coil below 0 °C, got {coil_temperature_in_celsius!r} °C.")
        heat_per_kilogram_in_joule = (
            cls.LATENT_HEAT_OF_FUSION_IN_JOULE_PER_KILOGRAM
            - cls.SPECIFIC_HEAT_OF_ICE_IN_JOULE_PER_KILOGRAM_PER_KELVIN * coil_temperature_in_celsius
        )
        return ice_mass_in_kilogram * heat_per_kilogram_in_joule / cls.DEFROST_EFFICIENCY_DIMENSIONLESS

    @classmethod
    def defrost_rates_in_watt(cls, *, coil_heat_in_joule: float) -> Tuple[float, float]:
        """Return the heat drawn from the water circuit and the compressor electricity of one defrost, in W.

        The reversed cycle gives the outdoor coil ``Q_coil`` over :attr:`DEFROST_DURATION_IN_SECONDS`. At its COP the
        compressor draws ``Q_coil / (COP dt)`` and the water circuit gives the rest. For example, 994.6 kJ over 180 s
        at a COP of 4 draw 4144 W from the water and 1381 W of electricity.

        Args:
            coil_heat_in_joule: The heat the whole event's outdoor coil needs, in J, 0 or more.

        Returns:
            The water-circuit heat and the electrical power, both in W, 0 or more.

        Raises:
            ValueError: If the coil heat is negative.
        """
        if coil_heat_in_joule < 0.0:
            raise ValueError(f"A defrost's coil heat is 0 J or more, got {coil_heat_in_joule!r} J.")
        coil_power_in_watt = coil_heat_in_joule / cls.DEFROST_DURATION_IN_SECONDS
        electrical_power_in_watt = coil_power_in_watt / cls.DEFROST_REVERSE_CYCLE_COP
        return coil_power_in_watt - electrical_power_in_watt, electrical_power_in_watt

    @classmethod
    def fine_step(
        cls,
        *,
        state: DefrostState,
        humidity_ratio_difference_in_kg_per_kg: float,
        coil_temperature_in_celsius: float,
        evaporator_heat_in_watt: float,
        duration_in_seconds: float,
        ice_mass_threshold_in_kilogram: float = ICE_MASS_THRESHOLD_IN_KILOGRAM,
    ) -> Tuple[DefrostState, DefrostContribution]:
        """Return the defrost state and the step's defrost contribution of one fine step, in kg, s, W and events.

        A running event uses its share of the step at the rates of :meth:`defrost_rates_in_watt` and ends when its
        time is up. Otherwise a warm coil (0 °C or above) melts any remaining partial ice; below 0 °C ice grows by
        :meth:`ice_growth_in_kilogram`, and reaching the threshold starts an event at the end of the step, with the
        coil heat of :meth:`melt_heat_in_joule`. The evaporator heat is the machine's rated air-side heat flow, a
        constant of its size, not its instantaneous compressor load; the caller stops growth and events while the
        machine is off.

        Args:
            state: The ice and the running event at the start of the step.
            humidity_ratio_difference_in_kg_per_kg: The air's humidity ratio minus saturation at the coil, in kg/kg.
            coil_temperature_in_celsius: The coil temperature, in °C.
            evaporator_heat_in_watt: The machine's rated evaporator heat flow, in W, 0 or more.
            duration_in_seconds: The step length, in s, above 0.
            ice_mass_threshold_in_kilogram: Ice mass at defrost initiation, in kg, above 0.

        Returns:
            The state at the end of the step and what this step defrosted.

        Raises:
            ValueError: If the step length or threshold is not positive, the evaporator heat or humidity-ratio
                difference is negative, or a defrost starts on a coil at or above 0 °C.
        """
        if not duration_in_seconds > 0.0 or evaporator_heat_in_watt < 0.0:
            raise ValueError(
                f"A fine defrost step needs a positive length and an evaporator heat of 0 W or more, got "
                f"{duration_in_seconds!r} s and {evaporator_heat_in_watt!r} W."
            )
        if ice_mass_threshold_in_kilogram <= 0.0:
            raise ValueError(
                f"An ice-mass threshold is above 0 kg, got {ice_mass_threshold_in_kilogram!r} kg."
            )
        if state.defrosts:
            event_seconds = min(state.remaining_defrost_time_in_seconds, duration_in_seconds)
            heat_in_watt, electrical_in_watt = cls.defrost_rates_in_watt(coil_heat_in_joule=state.event_coil_heat_in_joule)
            share = event_seconds / duration_in_seconds
            remaining = state.remaining_defrost_time_in_seconds - event_seconds
            next_state = (
                DefrostState.idle()
                if remaining <= 0.0
                else DefrostState(
                    ice_mass_in_kilogram=state.ice_mass_in_kilogram,
                    remaining_defrost_time_in_seconds=remaining,
                    event_coil_heat_in_joule=state.event_coil_heat_in_joule,
                )
            )
            return next_state, DefrostContribution(
                share_of_step=share,
                heat_drawn_from_circuit_in_watt=share * heat_in_watt,
                electrical_power_in_watt=share * electrical_in_watt,
                duration_in_seconds=event_seconds,
                events=0,
                heating_scale=1.0 - share,
            )
        if coil_temperature_in_celsius >= 0.0:
            return DefrostState.idle(), DefrostContribution.none()
        ice_mass_in_kilogram = state.ice_mass_in_kilogram + cls.ice_growth_in_kilogram(
            humidity_ratio_difference_in_kg_per_kg=humidity_ratio_difference_in_kg_per_kg,
            evaporator_heat_in_watt=evaporator_heat_in_watt,
            duration_in_seconds=duration_in_seconds,
        )
        if ice_mass_in_kilogram >= ice_mass_threshold_in_kilogram and evaporator_heat_in_watt > 0.0:
            coil_heat_in_joule = cls.melt_heat_in_joule(
                ice_mass_in_kilogram=ice_mass_in_kilogram, coil_temperature_in_celsius=coil_temperature_in_celsius
            )
            next_state = DefrostState(
                ice_mass_in_kilogram=ice_mass_in_kilogram,
                remaining_defrost_time_in_seconds=cls.DEFROST_DURATION_IN_SECONDS,
                event_coil_heat_in_joule=coil_heat_in_joule,
            )
            return next_state, DefrostContribution(
                share_of_step=0.0,
                heat_drawn_from_circuit_in_watt=0.0,
                electrical_power_in_watt=0.0,
                duration_in_seconds=0.0,
                events=1,
                heating_scale=1.0,
            )
        if ice_mass_in_kilogram == 0.0:
            return DefrostState.idle(), DefrostContribution.none()
        return (
            DefrostState(ice_mass_in_kilogram=min(ice_mass_in_kilogram, ice_mass_threshold_in_kilogram)),
            DefrostContribution.none(),
        )

    @classmethod
    def coarse_step(
        cls,
        *,
        humidity_ratio_difference_in_kg_per_kg: float,
        outdoor_temperature_in_celsius: float,
        coil_temperature_in_celsius: float,
        running_share: float,
        duration_in_seconds: float,
        ice_mass_threshold_in_kilogram: float = ICE_MASS_THRESHOLD_IN_KILOGRAM,
    ) -> DefrostContribution:
        """Return the defrost contribution of one coarse step, as an EnergyPlus time fraction of the running share.

        The fraction of :meth:`defrost_time_fraction` applies only to the share of the step the machine runs: a
        machine that is off does not defrost, and a machine running at part load ``r`` spends ``(1 - fraction) * r``
        heating (``heating_scale = 1 - fraction``) and ``fraction * r`` defrosting. Its heat and electricity use the
        same rates as a fine-step event (:meth:`defrost_rates_in_watt` with the threshold ice mass), so the two modes
        agree over a year across machine sizes.

        Args:
            humidity_ratio_difference_in_kg_per_kg: The air's humidity ratio minus saturation at the coil, in kg/kg.
            outdoor_temperature_in_celsius: The outdoor air temperature, in °C.
            coil_temperature_in_celsius: The coil temperature, in °C.
            running_share: The fraction of the step the machine runs, from 0 to 1.
            duration_in_seconds: The step length, in s, above 0.
            ice_mass_threshold_in_kilogram: Ice mass at defrost initiation, in kg, above 0.

        Returns:
            The step's defrost contribution.

        Raises:
            ValueError: If the running share is outside 0 to 1 or the step length or threshold is not positive.
        """
        if not 0.0 <= running_share <= 1.0:
            raise ValueError(f"A running share lies from 0 to 1, got {running_share!r}.")
        if not duration_in_seconds > 0.0:
            raise ValueError(f"A coarse defrost step needs a positive length, got {duration_in_seconds!r} s.")
        if ice_mass_threshold_in_kilogram <= 0.0:
            raise ValueError(
                f"An ice-mass threshold is above 0 kg, got {ice_mass_threshold_in_kilogram!r} kg."
            )
        fraction = cls.defrost_time_fraction(
            humidity_ratio_difference_in_kg_per_kg=humidity_ratio_difference_in_kg_per_kg,
            outdoor_temperature_in_celsius=outdoor_temperature_in_celsius,
        )
        share = fraction * running_share
        if share <= 0.0:
            return DefrostContribution.none()
        coil_heat_in_joule = cls.melt_heat_in_joule(
            ice_mass_in_kilogram=ice_mass_threshold_in_kilogram, coil_temperature_in_celsius=coil_temperature_in_celsius
        )
        heat_in_watt, electrical_in_watt = cls.defrost_rates_in_watt(coil_heat_in_joule=coil_heat_in_joule)
        return DefrostContribution(
            share_of_step=share,
            heat_drawn_from_circuit_in_watt=share * heat_in_watt,
            electrical_power_in_watt=share * electrical_in_watt,
            duration_in_seconds=share * duration_in_seconds,
            events=0,
            heating_scale=1.0 - fraction,
        )


def operation_with_defrost(
    *,
    operation: HeatPumpOperation,
    contribution: DefrostContribution,
    nominal_mass_flow_in_kg_per_second: float,
    space_heating_return_temperature_in_celsius: float,
    hot_water_return_temperature_in_celsius: float,
) -> HeatPumpOperation:
    """Return a heat pump step with its defrost share blended into its circuits, powers and outlets.

    A defrost share of the step runs the reversed cycle: its space-heating loop carries the melt heat out of the water
    at the nominal flow, its compressor electricity sits on the space-heating electricity output (matching the loop
    that carries the defrost flow and melt heat), and no heat is delivered to either circuit during that share. The
    heating operation is scaled by ``contribution.heating_scale`` (``1 - share`` in fine mode, ``1 - fraction`` in
    coarse mode so part-load operations are not scaled twice). Each outlet follows from the heat and the flow of its
    circuit, so the loop still books exactly the heat its water carries. For example, a whole 60 s step of defrost at
    4144 W and 0.333 kg/s publishes an outlet 2.98 K below the space-heating return, 1381 W of compressor electricity
    and a COP of 0.

    Args:
        operation: The defrost-free step at the frost-derated capacity and COP.
        contribution: What this step defrosts.
        nominal_mass_flow_in_kg_per_second: The secondary pump's nominal flow, in kg/s, above 0.
        space_heating_return_temperature_in_celsius: The space-heating circuit's return, in °C.
        hot_water_return_temperature_in_celsius: The hot-water circuit's return, in °C.

    Returns:
        The blended step.

    Raises:
        ValueError: If the nominal flow is not positive or the defrost share or heating scale lies outside 0 to 1.
    """
    share = contribution.share_of_step
    heating_scale = contribution.heating_scale
    if not 0.0 <= share <= 1.0:
        raise ValueError(f"A defrost share of a step lies from 0 to 1, got {share!r}.")
    if not 0.0 <= heating_scale <= 1.0:
        raise ValueError(f"A defrost heating scale lies from 0 to 1, got {heating_scale!r}.")
    if not nominal_mass_flow_in_kg_per_second > 0.0:
        raise ValueError(f"A defrost needs a nominal flow above 0 kg/s, got {nominal_mass_flow_in_kg_per_second!r} kg/s.")
    if share == 0.0 and heating_scale == 1.0:
        return operation
    heat_in_watt = contribution.heat_drawn_from_circuit_in_watt / share if share > 0.0 else 0.0
    electrical_in_watt = contribution.electrical_power_in_watt / share if share > 0.0 else 0.0

    thermal_space_heating_in_watt = heating_scale * operation.thermal_power_space_heating_in_watt - share * heat_in_watt
    thermal_hot_water_in_watt = heating_scale * operation.thermal_power_hot_water_in_watt
    mass_flow_space_heating = (
        heating_scale * operation.mass_flow_space_heating_in_kg_per_second + share * nominal_mass_flow_in_kg_per_second
    )
    mass_flow_hot_water = heating_scale * operation.mass_flow_hot_water_in_kg_per_second
    # Reverse-cycle defrost always runs on the space-heating loop (drawing melt heat from the SH buffer, never from the
    # potable DHW tank), so its compressor electricity sits on ElectricalInputPowerSH alongside that flow.
    electrical_space_heating = (
        heating_scale * operation.electrical_power_space_heating_in_watt + share * electrical_in_watt
    )
    electrical_hot_water = heating_scale * operation.electrical_power_hot_water_in_watt
    electrical_heating_rod = heating_scale * operation.electrical_power_heating_rod_in_watt
    electrical_cooling = heating_scale * operation.electrical_power_cooling_in_watt
    electrical_brine_pump = heating_scale * operation.electrical_power_brine_pump_in_watt
    net_thermal_in_watt = thermal_space_heating_in_watt + thermal_hot_water_in_watt
    heating_electricity_in_watt = electrical_space_heating + electrical_hot_water + electrical_heating_rod
    cop = (
        net_thermal_in_watt / heating_electricity_in_watt
        if heating_electricity_in_watt > 0.0 and net_thermal_in_watt > 0.0
        else 0.0
    )
    return HeatPumpOperation(
        thermal_power_space_heating_in_watt=thermal_space_heating_in_watt,
        thermal_power_hot_water_in_watt=thermal_hot_water_in_watt,
        electrical_power_space_heating_in_watt=electrical_space_heating,
        electrical_power_hot_water_in_watt=electrical_hot_water,
        electrical_power_cooling_in_watt=electrical_cooling,
        electrical_power_brine_pump_in_watt=electrical_brine_pump,
        electrical_power_heating_rod_in_watt=electrical_heating_rod,
        cop=cop,
        eer=operation.eer,
        outlet_temperature_space_heating_in_celsius=_outlet_temperature_in_celsius(
            thermal_power_in_watt=thermal_space_heating_in_watt,
            mass_flow_in_kg_per_second=mass_flow_space_heating,
            return_temperature_in_celsius=space_heating_return_temperature_in_celsius,
        ),
        outlet_temperature_hot_water_in_celsius=_outlet_temperature_in_celsius(
            thermal_power_in_watt=thermal_hot_water_in_watt,
            mass_flow_in_kg_per_second=mass_flow_hot_water,
            return_temperature_in_celsius=hot_water_return_temperature_in_celsius,
        ),
        mass_flow_space_heating_in_kg_per_second=mass_flow_space_heating,
        mass_flow_hot_water_in_kg_per_second=mass_flow_hot_water,
        defrost_heat_to_ambient_in_watt=share * (heat_in_watt + electrical_in_watt),
    )


def _outlet_temperature_in_celsius(
    *, thermal_power_in_watt: float, mass_flow_in_kg_per_second: float, return_temperature_in_celsius: float
) -> float:
    """Return the outlet temperature that carries a circuit's heat at its flow, in °C.

    A circuit with no flow moves no heat and publishes its return. The heat is positive while the machine heats the
    water and negative while the reversed cycle draws heat out of it.

    Args:
        thermal_power_in_watt: The circuit's heat, in W, signed.
        mass_flow_in_kg_per_second: The circuit's averaged flow, in kg/s, 0 or more.
        return_temperature_in_celsius: The circuit's return temperature, in °C.

    Returns:
        The outlet temperature, in °C.

    Raises:
        ValueError: If the flow is negative.
    """
    if mass_flow_in_kg_per_second < 0.0:
        raise ValueError(f"A circuit's flow is 0 kg/s or more, got {mass_flow_in_kg_per_second!r} kg/s.")
    if mass_flow_in_kg_per_second == 0.0:
        return return_temperature_in_celsius
    return return_temperature_in_celsius + thermal_power_in_watt / (
        mass_flow_in_kg_per_second * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K
    )
