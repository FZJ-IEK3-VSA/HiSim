"""Frost on an air/water heat pump's evaporator and the reverse cycle that melts it.

The air/water machine loses capacity and COP while frost blocks its evaporator, and a reverse-cycle defrost takes the
melt heat out of the water circuit. At steps up to the package's part-load threshold
(``SimulationParameters.part_load_above_seconds``, 600 s by default) one ice mass grows on the coil and a discrete
defrost event melts it (Zanetti et al. 2025, Building Simulation 2025, doi:10.26868/25222708.2025.1497; the ice-mass
approach of AixLib, Wüllhorst et al. 2021, doi:10.3384/ecp21181561). Above the threshold a single step cannot resolve
an event, so the EnergyPlus/DOE-2 defrost time fraction averages it (EnergyPlus Engineering Reference, DX heating coil
defrost).

Both modes read the same outdoor air state: the relative humidity in %, the air temperature in °C and the station
pressure in Pa give the air's humidity ratio, and the difference to saturation at the coil temperature in kg/kg drives
frosting. There is no fixed fallback humidity: dry air (0 % relative humidity) gives no frost and is how a test gets a
defrost-free reference.

:class:`AirSourceDefrost` is the subcomponent: it holds the sourced constants and the laws, and is built once per
machine from its rated thermal power. :class:`DefrostState` is the ice mass and the running defrost event a component
saves and restores between steps. :class:`DefrostContribution` is what one step of defrosting adds to the heat pump's
ports.
"""

import dataclasses
import math
from dataclasses import dataclass
from typing import ClassVar, NamedTuple, Tuple

from hisim import hydronics
from hisim.components.more_advanced_heat_pump.carnot_cop import CarnotEfficiencyCop, HeatSourceType
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpOperation
from hisim.config import Size, SizingLaw, law
from hisim.subcomponents.base import Subcomponent


class DefrostState(NamedTuple):
    """The ice on the evaporator and the reverse-cycle event that is melting it, at the start of a step.

    ``ice_mass_in_kilogram`` grows while the coil frosts and is 0 again when the event ends. An ongoing event carries
    the remaining defrost time in s and the heat in J its outdoor coil needs over the whole event, so a step that
    covers only part of an event draws only that part. For example, a 60 s step of a 180 s event with 994.6 kJ of coil
    heat draws a third of it, 331.5 kJ. The state is a ``NamedTuple``: a step builds a new one only where the ice or the
    event changes (coding style §2, rule 12).
    """

    #: Ice on the evaporator, in kg, from 0 up to the threshold plus one step's growth: the step that crosses the
    #: threshold starts an event that melts all of it.
    ice_mass_in_kilogram: float = 0.0
    #: Time left of the running reverse-cycle defrost, in s; 0 while the machine is not defrosting.
    remaining_defrost_time_in_seconds: float = 0.0
    #: Heat the outdoor coil needs to melt the whole event's ice, in J; 0 without an event.
    event_coil_heat_in_joule: float = 0.0

    @classmethod
    def idle(cls) -> "DefrostState":
        """Return a clean coil that is not defrosting."""
        return cls()

    @property
    def defrosts(self) -> bool:
        """Whether a reverse-cycle defrost is running."""
        return self.remaining_defrost_time_in_seconds > 0.0


class DefrostContribution(NamedTuple):
    """What one step of defrosting adds to the heat pump's ports and state.

    ``share_of_step`` is the fraction of the step the reverse cycle runs in. ``share_of_running_time`` is the
    fraction of the machine's running time it runs in; the heating operation, already the step's average at its
    running share, is scaled by its complement. At fine steps the machine runs whole steps, so both shares are equal;
    at coarse steps the first is the time fraction times the running share and the second the time fraction alone.
    The two powers are averages over the whole step in W. ``duration_in_seconds`` is the defrost time inside this
    step, and ``events`` counts the events that started in it.
    """

    share_of_step: float
    share_of_running_time: float
    heat_drawn_from_circuit_in_watt: float
    electrical_power_in_watt: float
    duration_in_seconds: float
    events: int

    @classmethod
    def none(cls) -> "DefrostContribution":
        """Return a step that does not defrost."""
        return cls(
            share_of_step=0.0,
            share_of_running_time=0.0,
            heat_drawn_from_circuit_in_watt=0.0,
            electrical_power_in_watt=0.0,
            duration_in_seconds=0.0,
            events=0,
        )


class DefrostAir(NamedTuple):
    """The outdoor air state one step of an air-source heat pump reads."""

    outdoor_temperature_in_celsius: float
    relative_humidity_in_percent: float
    pressure_in_pascal: float


class FrostConditions(NamedTuple):
    """What the outdoor air of one step means for the evaporator: its humidity-ratio difference and its coil temperature."""

    #: The air's humidity ratio minus saturation at the coil, in kg/kg, 0 where frost cannot grow.
    humidity_ratio_difference_in_kg_per_kg: float
    #: The evaporator coil temperature, in °C.
    coil_temperature_in_celsius: float
    #: The outdoor air temperature, in °C.
    outdoor_temperature_in_celsius: float


@dataclass(frozen=True)
class AirSourceDefrost(Subcomponent):
    """The sourced laws of evaporator frosting and reverse-cycle defrosting of one air/water heat pump.

    A step up to the part-load threshold resolves an event: ice grows in proportion to the humidity-ratio difference
    between the air and saturation at the coil and to the heat the evaporator actually takes from the air in the
    step, and at the threshold mass the machine reverses its cycle for :attr:`DEFROST_DURATION_IN_SECONDS`. A longer
    step uses the defrost time fraction instead, read at the evaporator load of the step's running time. Both modes
    take the same heat from the water circuit and reject it, with the compressor's electricity, at the outdoor coil;
    only the fraction of the step they run in differs.

    Frost is the water the coil takes out of the air it cools, and the air it cools in a step is the air that gives
    the evaporator its heat: a machine that modulates down to half its heat draws half the heat from the air and
    collects half the frost (owner decision of 2026-12-15: frost grows in proportion to the evaporator heat flow).
    The ice mass that starts a defrost scales with the machine's rated thermal power, the size of its coil (owner
    decision D1 of 2026-12-14). So a machine of any size at full load defrosts as often as one of 8 kW in the same
    weather, and its defrost heat grows with its size in both modes.

    The two calibration constants, :attr:`ICE_GROWTH_COEFFICIENT_IN_KILOGRAM_PER_JOULE` and
    :attr:`DEFROST_TIME_FRACTION_SCALE`, are fitted to the COP target of the heat-pump model rework: 0.90 of the
    defrost-free COP at A2 and 84 % relative humidity, in both modes, with the frost derate inside (owner decision D5
    of 2026-12-14). ``scripts/fit_heat_pump_defrost.py`` reproduces the fit; the rating and its SCOP calibration never
    include defrost. Build an instance with :meth:`for_rated_thermal_power`.
    """

    #: Ice mass at which a fine-step machine starts a reverse cycle, in kg.
    ice_mass_threshold_in_kilogram: float
    #: The machine's rated evaporator heat flow, in W: the heat its evaporator takes from the outdoor air at its
    #: rated thermal power. The reference of the coarse step's evaporator load (:meth:`coarse_step`).
    rated_evaporator_heat_in_watt: float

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

    #: At and above this outdoor temperature the EnergyPlus/DOE-2 defrost model is off, in °C (EnergyPlus Engineering
    #: Reference, DX heating coil defrost: 5 °C). Both modes use it, so the fine-step and the coarse-step model frost
    #: in the same weather; the fine-step model also clears its ice there (:meth:`passively_melted`).
    MAXIMUM_DEFROST_OUTDOOR_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 5.0

    #: The EnergyPlus/DOE-2 defrost time fraction constant, in kg/kg (Engineering Reference, DX heating coil
    #: defrost): ``f = 1 / (1 + 0.01446 / dw)``. EnergyPlus's constant 0.917 capacity derate is deliberately not used:
    #: the fraction itself already reduces the delivered heat (owner decision 3 of 2026-10-21).
    ENERGY_PLUS_DEFROST_CONSTANT_IN_KG_PER_KG: ClassVar[float] = 0.01446

    #: The scale on the defrost time fraction, dimensionless. Fitted to the A2/84 % COP multiplier of 0.90 at full load,
    #: with the average frost derate inside (``scripts/fit_heat_pump_defrost.py``).
    DEFROST_TIME_FRACTION_SCALE: ClassVar[float] = 1.0230

    #: Ice mass at which a reverse cycle starts, per watt of the machine's rated thermal power, in kg/W: 0.25 kg per
    #: kW. Residential evaporators of an 8 kW unit hold about 0.5 to 2 kg of frost at defrost initiation (Zanetti et
    #: al. 2025; AixLib's ice-mass model); the upper end, 2 kg at 8 kW, scales with the coil and so with the rated
    #: power (owner decision D1 of 2026-12-14; EnergyPlus also scales its defrost power with the rated capacity).
    ICE_MASS_THRESHOLD_PER_RATED_THERMAL_POWER_IN_KILOGRAM_PER_WATT: ClassVar[float] = 2.5e-4

    #: Capacity and COP loss at the threshold ice mass, as a share of the defrost-free values, dimensionless; the loss
    #: grows linearly with the ice mass (AixLib's ice-mass approach). Derived from the A2 points of the Keymark
    #: population: an EN 14511 A2 test runs inside its window without a defrost (Nordsyn 2019), so a certified A2 point
    #: carries the frost build-up of the window, and the certified A2 points sit within about 1 % (median) of the line
    #: between A-7 and A7 (owner decision 3 of 2026-10-21; tag
    #: ``measurements/heat-pump-model-rework``, ``keymark_eval/a2_dip.txt``). A linear loss that averages 1 % over a
    #: build-up from a clean coil to the threshold is 2 % at the threshold. An estimate: the window need not cover a
    #: whole build-up, so 2 % is an upper reading of that 1 %.
    MAXIMUM_FROST_DERATE_DIMENSIONLESS: ClassVar[float] = 0.02

    #: Ice grown per joule of evaporator heat and per kg/kg of humidity-ratio difference, in kg/J. Fitted to the A2/84 %
    #: COP multiplier of 0.90 at full load, with the average frost derate inside (``scripts/fit_heat_pump_defrost.py``).
    ICE_GROWTH_COEFFICIENT_IN_KILOGRAM_PER_JOULE: ClassVar[float] = 1.3491e-4

    #: The machine's rated evaporator heat flow as a share of its rated thermal power, dimensionless. The Carnot-
    #: efficiency COP of 3.71 at the A2/W35 calibration point gives ``1 - 1/3.71 = 0.73``. It is the reference the
    #: coarse step's evaporator load is measured against; the ice itself grows with the evaporator heat of the step.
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

    #: The melting point of ice, in °C: the temperature of the outdoor coil the reversed cycle heats, and the lowest
    #: temperature of the water circuit it draws from.
    ICE_MELTING_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 0.0

    #: Relative humidity of the EN 14511-2 A2 wet-bulb rating condition (2 °C dry bulb, 1 °C wet bulb -> 84 % RH),
    #: in %, which is also the calibration point of :attr:`DEFROST_TIME_FRACTION_SCALE` and
    #: :attr:`ICE_GROWTH_COEFFICIENT_IN_KILOGRAM_PER_JOULE` (``scripts/fit_heat_pump_defrost.py``). Used as the
    #: design-point frosting humidity in :meth:`integrated_capacity_factor`.
    DESIGN_RELATIVE_HUMIDITY_IN_PERCENT: ClassVar[float] = 84.0

    #: Standard sea-level atmospheric pressure, in Pa (ISO 2533 / DIN EN 14511-2 standard atmosphere), used to
    #: evaluate the design-point humidity ratio in :meth:`integrated_capacity_factor`.
    STANDARD_ATMOSPHERIC_PRESSURE_IN_PASCAL: ClassVar[float] = 101325.0

    def __post_init__(self) -> None:
        """Refuse a non-finite or non-positive threshold or rated evaporator heat."""
        if not math.isfinite(self.ice_mass_threshold_in_kilogram) or self.ice_mass_threshold_in_kilogram <= 0.0:
            raise ValueError(
                f"An ice-mass threshold is a finite mass above 0 kg, got {self.ice_mass_threshold_in_kilogram!r} kg."
            )
        if not math.isfinite(self.rated_evaporator_heat_in_watt) or self.rated_evaporator_heat_in_watt <= 0.0:
            raise ValueError(
                f"A rated evaporator heat is a finite power above 0 W, got {self.rated_evaporator_heat_in_watt!r} W."
            )

    @classmethod
    def for_rated_thermal_power(cls, rated_thermal_power_in_watt: float) -> "AirSourceDefrost":
        """Return the defrost model of a machine of a rated thermal power.

        The threshold ice mass and the rated evaporator heat flow both scale with the rated power. For example,
        8,000 W give a threshold of 2 kg and an evaporator heat flow of 5,840 W; 4,000 W give 1 kg and 2,920 W.

        Args:
            rated_thermal_power_in_watt: The machine's rated thermal power, in W, above 0.

        Returns:
            The machine's defrost model.

        Raises:
            ValueError: If the rated power is not a positive finite number.
        """
        if not math.isfinite(rated_thermal_power_in_watt) or rated_thermal_power_in_watt <= 0.0:
            raise ValueError(f"A defrosting machine has a rated thermal power above 0 W, got {rated_thermal_power_in_watt!r} W.")
        return cls(
            ice_mass_threshold_in_kilogram=cls.ICE_MASS_THRESHOLD_PER_RATED_THERMAL_POWER_IN_KILOGRAM_PER_WATT * rated_thermal_power_in_watt,
            rated_evaporator_heat_in_watt=cls.RATED_EVAPORATOR_HEAT_SHARE_OF_THERMAL_POWER * rated_thermal_power_in_watt,
        )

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

        Frost grows only below 5 °C outdoor, with the coil below the air's dew point; every other step gives 0. Below
        5 °C outdoor the coil is always below 0 °C (it reaches 0 °C only at 10.47 °C outdoor), so the dew point is the
        only other condition. The difference is at least 0. For example, 2 °C at 84 % relative humidity and 101325 Pa
        gives 0.00142 kg/kg; dry air gives 0.

        Args:
            air: The outdoor air state.

        Returns:
            The humidity-ratio difference, in kg/kg, 0 or more.

        Raises:
            ValueError: If the relative humidity lies outside 0 to 100 %, or the pressure is not positive in the frost
                window.
        """
        if not 0.0 <= air.relative_humidity_in_percent <= 100.0:
            raise ValueError(f"A relative humidity lies from 0 to 100 %, got {air.relative_humidity_in_percent!r} %.")
        if air.relative_humidity_in_percent == 0.0 or air.outdoor_temperature_in_celsius >= cls.MAXIMUM_DEFROST_OUTDOOR_TEMPERATURE_IN_CELSIUS:
            return 0.0
        coil_temperature_in_celsius = cls.coil_temperature_in_celsius(air.outdoor_temperature_in_celsius)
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
    def frost_conditions(cls, air: DefrostAir) -> FrostConditions:
        """Return what one step's outdoor air means for the evaporator: the humidity-ratio difference and the coil temperature.

        For example, A2 air at 84 % relative humidity gives 0.00142 kg/kg and -6.949 °C.

        Args:
            air: The outdoor air state.

        Returns:
            The humidity-ratio difference, the coil temperature and the outdoor temperature.
        """
        return FrostConditions(
            humidity_ratio_difference_in_kg_per_kg=cls.humidity_ratio_difference_in_kg_per_kg(air),
            coil_temperature_in_celsius=cls.coil_temperature_in_celsius(air.outdoor_temperature_in_celsius),
            outdoor_temperature_in_celsius=air.outdoor_temperature_in_celsius,
        )

    def capacity_and_cop_factor(self, ice_mass_in_kilogram: float) -> float:
        """Return the share of defrost-free capacity and COP the frosted evaporator still has, dimensionless.

        The loss grows linearly with the ice mass, to :attr:`MAXIMUM_FROST_DERATE_DIMENSIONLESS` at the threshold,
        and stays there above it. For example, one quarter of the threshold ice gives 0.995.

        Args:
            ice_mass_in_kilogram: Ice on the coil, in kg, 0 or more.

        Returns:
            The factor, from 0.98 to 1.

        Raises:
            ValueError: If the ice mass is negative.
        """
        if ice_mass_in_kilogram < 0.0:
            raise ValueError(f"An ice mass is a mass of 0 kg or more, got {ice_mass_in_kilogram!r} kg.")
        share_of_threshold = min(ice_mass_in_kilogram / self.ice_mass_threshold_in_kilogram, 1.0)
        return 1.0 - self.MAXIMUM_FROST_DERATE_DIMENSIONLESS * share_of_threshold

    @classmethod
    def average_frost_factor(cls, humidity_ratio_difference_in_kg_per_kg: float) -> float:
        """Return the capacity and COP factor a coarse step's heating share runs at, dimensionless.

        A coarse step cannot follow the ice mass, so where frost grows it uses the mean of the fine-step factor over a
        build-up from a clean coil to the threshold, ``1 - MAXIMUM_FROST_DERATE / 2``, and 1 where frost cannot grow.
        For example, A2 air at 84 % gives 0.99, dry air 1.

        Args:
            humidity_ratio_difference_in_kg_per_kg: The air's humidity ratio minus saturation at the coil, in kg/kg.

        Returns:
            The factor, 0.99 or 1.

        Raises:
            ValueError: If the humidity-ratio difference is negative.
        """
        if humidity_ratio_difference_in_kg_per_kg < 0.0:
            raise ValueError(f"A humidity-ratio difference is 0 or more, got {humidity_ratio_difference_in_kg_per_kg!r} kg/kg.")
        if humidity_ratio_difference_in_kg_per_kg == 0.0:
            return 1.0
        return 1.0 - cls.MAXIMUM_FROST_DERATE_DIMENSIONLESS / 2.0

    @classmethod
    def ice_growth_in_kilogram(
        cls, *, humidity_ratio_difference_in_kg_per_kg: float, evaporator_heat_in_watt: float, duration_in_seconds: float
    ) -> float:
        """Return the ice grown on the evaporator in one step, in kg.

        The mass is proportional to the humidity-ratio difference between the air and saturation at the coil, and to
        the heat the evaporator takes from the air, ``k dw Q_evap dt``. For example, 0.00142 kg/kg, 5764 W of
        evaporator heat (an 8 kW machine at full load at A2) and 60 s grow 0.0662 kg at the fitted coefficient.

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
    def defrost_time_fraction(
        cls, *, humidity_ratio_difference_in_kg_per_kg: float, outdoor_temperature_in_celsius: float, evaporator_load_ratio: float
    ) -> float:
        """Return the share of a coarse step's running time the machine spends defrosting, dimensionless.

        The EnergyPlus/DOE-2 fraction is ``1 / (1 + 0.01446 / dw)``, scaled by the fitted
        :attr:`DEFROST_TIME_FRACTION_SCALE`. It reads the frost a coil collects at its nominal load: its frosting time
        is inversely proportional to ``dw``. A coil that takes ``L`` times its rated heat from the air cools ``L`` times
        the air and frosts ``L`` times as fast, so the fraction reads ``dw L`` in place of ``dw``, the same coupling as
        the fine step's ice growth. At or above 5 °C outdoor, without a humidity-ratio difference or without load it is
        0. For example, dw = 0.00142 kg/kg at 2 °C and the rated load (L = 1) gives 0.0914, at half of it 0.0478, and
        dw L = 0.01446 kg/kg gives half the scale, 0.5115.

        Args:
            humidity_ratio_difference_in_kg_per_kg: The air's humidity ratio minus saturation at the coil, in kg/kg.
            outdoor_temperature_in_celsius: The outdoor air temperature, in °C.
            evaporator_load_ratio: The evaporator heat of the running time over the rated evaporator heat,
                dimensionless, 0 or more.

        Returns:
            The defrost time fraction, from 0 to 1.

        Raises:
            ValueError: If the humidity-ratio difference or the load ratio is negative.
        """
        if humidity_ratio_difference_in_kg_per_kg < 0.0 or evaporator_load_ratio < 0.0:
            raise ValueError(
                f"A humidity-ratio difference and an evaporator load ratio are 0 or more, got "
                f"{humidity_ratio_difference_in_kg_per_kg!r} kg/kg and {evaporator_load_ratio!r}."
            )
        frosting_difference_in_kg_per_kg = humidity_ratio_difference_in_kg_per_kg * evaporator_load_ratio
        if outdoor_temperature_in_celsius >= cls.MAXIMUM_DEFROST_OUTDOOR_TEMPERATURE_IN_CELSIUS or frosting_difference_in_kg_per_kg == 0.0:
            return 0.0
        fraction = cls.DEFROST_TIME_FRACTION_SCALE / (1.0 + cls.ENERGY_PLUS_DEFROST_CONSTANT_IN_KG_PER_KG / frosting_difference_in_kg_per_kg)
        return min(fraction, 1.0)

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
    def reverse_cycle_cop(cls) -> float:
        """Return the COP of the reversed cycle that heats the outdoor coil from the water circuit, dimensionless.

        In a defrost the outdoor coil is the condenser, at the melting point of its ice, 0 °C, and the water circuit,
        at 0 °C or warmer, is the evaporator. The heat flows downhill, so the lift from the water to the coil is 0 K
        or negative, and the machine's own Carnot-efficiency law (:class:`CarnotEfficiencyCop`, air) holds it at its
        minimal lift of 12 K, the edge of the certified data. The COP is then ``0.451 * 273.15 / (12 + 4.45) = 7.49``
        for every water temperature above -12 °C. The coil gets ``Q_water + W``, so the water gives
        ``Q_coil (1 - 1/COP)`` and the compressor ``Q_coil / COP``.

        Returns:
            The reversed cycle's COP, the coil heat over the compressor's electricity.
        """
        return CarnotEfficiencyCop.cop(
            HeatSourceType.AIR,
            source_temperature_in_celsius=cls.ICE_MELTING_TEMPERATURE_IN_CELSIUS,
            outlet_temperature_in_celsius=cls.ICE_MELTING_TEMPERATURE_IN_CELSIUS,
        )

    @classmethod
    def defrost_rates_in_watt(cls, *, coil_heat_in_joule: float) -> Tuple[float, float]:
        """Return the heat drawn from the water circuit and the compressor electricity of one defrost, in W.

        The reversed cycle gives the outdoor coil ``Q_coil`` over :attr:`DEFROST_DURATION_IN_SECONDS`. At its COP
        (:meth:`reverse_cycle_cop`) the compressor draws ``Q_coil / (COP dt)`` and the water circuit gives the rest.
        For example, 994.6 kJ over 180 s at a COP of 7.49 draw 4787 W from the water and 738 W of electricity.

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
        electrical_power_in_watt = coil_power_in_watt / cls.reverse_cycle_cop()
        return coil_power_in_watt - electrical_power_in_watt, electrical_power_in_watt

    @classmethod
    def passively_melted(
        cls, state: DefrostState, outdoor_temperature_in_celsius: float, *, running: bool = True
    ) -> DefrostState:
        """Return the ice state after the outdoor air has cleared the coil, where it does.

        At and above :attr:`MAXIMUM_DEFROST_OUTDOOR_TEMPERATURE_IN_CELSIUS` no frost grows, and the air, above 5 °C,
        melts what is left on the coil while the compressor stands still between its runs; EnergyPlus treats a coil
        there as frost-free. So the ice of the last frosty step does not stay on the coil, costing capacity and COP,
        until the next frost. An actively running event ends as it would: its heat is already committed; a paused
        event while the machine is off (``running=False``) melts passively too so it cannot fire later in warm weather.
        For example, 1.2 kg of ice at 6 °C outdoor become 0 kg; at 2 °C they stay.

        Args:
            state: The ice and the running event at the start of the step.
            outdoor_temperature_in_celsius: The outdoor air temperature, in °C.
            running: Whether the machine is running in this step. When ``False``, a paused defrost event is cleared at
                or above 5 °C as well.

        Returns:
            The state with the ice cleared at or above 5 °C, else ``state`` itself.
        """
        if outdoor_temperature_in_celsius < cls.MAXIMUM_DEFROST_OUTDOOR_TEMPERATURE_IN_CELSIUS:
            return state
        if state.defrosts and running:
            return state
        if state.ice_mass_in_kilogram > 0.0 or state.defrosts:
            return DefrostState.idle()
        return state

    def fine_step(
        self, *, state: DefrostState, frost: FrostConditions, evaporator_heat_in_watt: float, duration_in_seconds: float
    ) -> Tuple[DefrostState, DefrostContribution]:
        """Return the defrost state and the step's defrost contribution of one fine step of a running machine.

        A running event uses its share of the step at the rates of :meth:`defrost_rates_in_watt` and ends when its
        time is up. Otherwise ice grows by :meth:`ice_growth_in_kilogram` at the heat the evaporator takes from the air
        in the step, so a machine modulated down to half its heat collects half the frost; reaching the threshold
        starts an event at the end of the step, with the coil heat of :meth:`melt_heat_in_joule` for all the ice on the
        coil. The caller stops growth and events while the machine is off. For example, a 60 s step at A2/84 % with
        the 5764 W evaporator heat of an 8 kW machine at full load grows 0.0662 kg, and the 31st such step from a clean
        coil starts an event.

        Args:
            state: The ice and the running event at the start of the step.
            frost: The step's humidity-ratio difference and coil temperature.
            evaporator_heat_in_watt: The heat the evaporator takes from the outdoor air, averaged over the step, in W,
                0 or more.
            duration_in_seconds: The step length, in s, above 0.

        Returns:
            The state at the end of the step and what this step defrosted.

        Raises:
            ValueError: If the step length is not positive, the humidity-ratio difference or the evaporator heat is
                negative, or an event starts with the coil at or above 0 °C.
        """
        if not duration_in_seconds > 0.0:
            raise ValueError(f"A fine defrost step needs a positive length, got {duration_in_seconds!r} s.")
        if state.defrosts:
            event_seconds = min(state.remaining_defrost_time_in_seconds, duration_in_seconds)
            heat_in_watt, electrical_in_watt = self.defrost_rates_in_watt(coil_heat_in_joule=state.event_coil_heat_in_joule)
            share = event_seconds / duration_in_seconds
            remaining = state.remaining_defrost_time_in_seconds - event_seconds
            next_state = (
                DefrostState(state.ice_mass_in_kilogram, remaining, state.event_coil_heat_in_joule)
                if remaining > 0.0
                else DefrostState.idle()
            )
            return next_state, DefrostContribution(
                share_of_step=share,
                share_of_running_time=share,
                heat_drawn_from_circuit_in_watt=share * heat_in_watt,
                electrical_power_in_watt=share * electrical_in_watt,
                duration_in_seconds=event_seconds,
                events=0,
            )
        growth_in_kilogram = self.ice_growth_in_kilogram(
            humidity_ratio_difference_in_kg_per_kg=frost.humidity_ratio_difference_in_kg_per_kg,
            evaporator_heat_in_watt=evaporator_heat_in_watt,
            duration_in_seconds=duration_in_seconds,
        )
        if growth_in_kilogram == 0.0:
            return state, DefrostContribution.none()
        ice_mass_in_kilogram = state.ice_mass_in_kilogram + growth_in_kilogram
        if ice_mass_in_kilogram < self.ice_mass_threshold_in_kilogram:
            return DefrostState(ice_mass_in_kilogram=ice_mass_in_kilogram), DefrostContribution.none()
        coil_heat_in_joule = self.melt_heat_in_joule(
            ice_mass_in_kilogram=ice_mass_in_kilogram, coil_temperature_in_celsius=frost.coil_temperature_in_celsius
        )
        next_state = DefrostState(
            ice_mass_in_kilogram=ice_mass_in_kilogram,
            remaining_defrost_time_in_seconds=self.DEFROST_DURATION_IN_SECONDS,
            event_coil_heat_in_joule=coil_heat_in_joule,
        )
        return next_state, DefrostContribution(
            share_of_step=0.0,
            share_of_running_time=0.0,
            heat_drawn_from_circuit_in_watt=0.0,
            electrical_power_in_watt=0.0,
            duration_in_seconds=0.0,
            events=1,
        )

    def coarse_step(
        self, *, frost: FrostConditions, evaporator_heat_in_watt: float, running_share: float, duration_in_seconds: float
    ) -> DefrostContribution:
        """Return the defrost contribution of one coarse step, as an EnergyPlus time fraction of the running time.

        The fraction ``f`` of :meth:`defrost_time_fraction` is a share of the time the machine runs: a machine that is
        off does not defrost. It reads the evaporator load of the running time, the step's evaporator heat over the
        running share and the rated evaporator heat. So the reverse cycle runs ``f r`` of the step at running share
        ``r``, the heating operation keeps ``1 - f`` of its heat, and the heat and electricity use the
        rates of a fine-step event at the threshold ice mass (:meth:`defrost_rates_in_watt`), so the two modes draw the
        same heat per defrost second. For example, an 8 kW machine at A2/84 % running 0.4 of a 900 s step at the
        rated evaporator load defrosts for 32.9 s and draws 175.0 W from the water on average over the step.

        Args:
            frost: The step's humidity-ratio difference, coil temperature and outdoor temperature.
            evaporator_heat_in_watt: The heat the evaporator takes from the outdoor air, averaged over the step, in W,
                0 or more.
            running_share: The fraction of the step the machine runs, from 0 to 1.
            duration_in_seconds: The step length, in s, above 0.

        Returns:
            The step's defrost contribution.

        Raises:
            ValueError: If the running share is outside 0 to 1, the evaporator heat is negative or the step length is
                not positive.
        """
        if not 0.0 <= running_share <= 1.0:
            raise ValueError(f"A running share lies from 0 to 1, got {running_share!r}.")
        if not duration_in_seconds > 0.0:
            raise ValueError(f"A coarse defrost step needs a positive length, got {duration_in_seconds!r} s.")
        if evaporator_heat_in_watt < 0.0:
            raise ValueError(f"An evaporator heat is 0 W or more, got {evaporator_heat_in_watt!r} W.")
        if running_share == 0.0:
            return DefrostContribution.none()
        fraction = self.defrost_time_fraction(
            humidity_ratio_difference_in_kg_per_kg=frost.humidity_ratio_difference_in_kg_per_kg,
            outdoor_temperature_in_celsius=frost.outdoor_temperature_in_celsius,
            evaporator_load_ratio=evaporator_heat_in_watt / (running_share * self.rated_evaporator_heat_in_watt),
        )
        share = fraction * running_share
        if share <= 0.0:
            return DefrostContribution.none()
        coil_heat_in_joule = self.melt_heat_in_joule(
            ice_mass_in_kilogram=self.ice_mass_threshold_in_kilogram, coil_temperature_in_celsius=frost.coil_temperature_in_celsius
        )
        heat_in_watt, electrical_in_watt = self.defrost_rates_in_watt(coil_heat_in_joule=coil_heat_in_joule)
        return DefrostContribution(
            share_of_step=share,
            share_of_running_time=fraction,
            heat_drawn_from_circuit_in_watt=share * heat_in_watt,
            electrical_power_in_watt=share * electrical_in_watt,
            duration_in_seconds=share * duration_in_seconds,
            events=0,
        )

    @classmethod
    def integrated_capacity_factor(
        cls,
        *,
        outdoor_temperature_in_celsius: float,
        flow_temperature_in_celsius: float,
        relative_humidity_in_percent: float = DESIGN_RELATIVE_HUMIDITY_IN_PERCENT,
        pressure_in_pascal: float = STANDARD_ATMOSPHERIC_PRESSURE_IN_PASCAL,
    ) -> float:
        """Return the steady-cycle net-to-gross full-load capacity fraction of an air/water heat pump, dimensionless.

        Evaluates this frost-and-defrost model at full load at the given outdoor air state and condenser outlet
        temperature. During the heating share ``1 - f`` of a frosting cycle the coil delivers ``phi * P_rated``
        (with ``phi = average_frost_factor(dw)``); during the defrost share ``f`` the reverse cycle draws
        ``q_defrost`` out of the water circuit. Because both the threshold ice mass and the rated evaporator heat
        scale linearly with ``P_rated``, the net integrated capacity fraction
        ``eta = (1 - f) * phi - f * (q_defrost / P_rated)`` is independent of machine size. Where frost cannot grow
        (outdoor temperature at or above 5 °C, dry air, coil above dew point, or no evaporator heat drawn from the
        air) it returns 1.0. For example, at -7 °C / W52 and 84 % RH (Aachen design point) it returns 0.9370; at
        -3 °C / W45 and 84 % RH (Dublin design point) 0.9059; at 2 °C / W35 and 84 % RH (EN 14511 A2) 0.8465.

        Args:
            outdoor_temperature_in_celsius: Outdoor air temperature, in °C.
            flow_temperature_in_celsius: Condenser outlet temperature, in °C.
            relative_humidity_in_percent: Outdoor relative humidity, in %, from 0 to 100.
            pressure_in_pascal: Station atmospheric pressure, in Pa, above 0.

        Returns:
            The steady-cycle integrated capacity-retention factor ``eta_defrost`` in (0, 1].

        Raises:
            ValueError: If any input is non-finite or out of range, or if the net capacity factor is not positive.
        """
        if not (math.isfinite(outdoor_temperature_in_celsius) and math.isfinite(flow_temperature_in_celsius)):
            raise ValueError(
                "Outdoor and flow temperatures must be finite numbers in °C, got "
                f"{outdoor_temperature_in_celsius!r} °C and {flow_temperature_in_celsius!r} °C."
            )
        if not (math.isfinite(relative_humidity_in_percent) and math.isfinite(pressure_in_pascal)):
            raise ValueError(
                "Relative humidity and station pressure must be finite numbers, got "
                f"{relative_humidity_in_percent!r} % and {pressure_in_pascal!r} Pa."
            )
        frost = cls.frost_conditions(
            DefrostAir(
                outdoor_temperature_in_celsius=outdoor_temperature_in_celsius,
                relative_humidity_in_percent=relative_humidity_in_percent,
                pressure_in_pascal=pressure_in_pascal,
            )
        )
        difference_in_kg_per_kg = frost.humidity_ratio_difference_in_kg_per_kg
        if difference_in_kg_per_kg == 0.0:
            return 1.0
        frost_factor = cls.average_frost_factor(difference_in_kg_per_kg)
        cop = CarnotEfficiencyCop.cop(
            HeatSourceType.AIR,
            source_temperature_in_celsius=outdoor_temperature_in_celsius,
            outlet_temperature_in_celsius=flow_temperature_in_celsius,
        )
        evaporator_heat_share = frost_factor - 1.0 / cop
        if evaporator_heat_share <= 0.0:
            return 1.0
        evaporator_load_ratio = evaporator_heat_share / cls.RATED_EVAPORATOR_HEAT_SHARE_OF_THERMAL_POWER
        defrost_fraction = cls.defrost_time_fraction(
            humidity_ratio_difference_in_kg_per_kg=difference_in_kg_per_kg,
            outdoor_temperature_in_celsius=outdoor_temperature_in_celsius,
            evaporator_load_ratio=evaporator_load_ratio,
        )
        coil_heat_per_watt = cls.melt_heat_in_joule(
            ice_mass_in_kilogram=cls.ICE_MASS_THRESHOLD_PER_RATED_THERMAL_POWER_IN_KILOGRAM_PER_WATT,
            coil_temperature_in_celsius=frost.coil_temperature_in_celsius,
        )
        defrost_heat_per_watt, _ = cls.defrost_rates_in_watt(coil_heat_in_joule=coil_heat_per_watt)
        eta = (1.0 - defrost_fraction) * frost_factor - defrost_fraction * defrost_heat_per_watt
        if not (math.isfinite(eta) and eta > 0.0):
            raise ValueError(
                f"Integrated capacity factor must be positive and finite, got {eta!r} at "
                f"{outdoor_temperature_in_celsius!r} °C / W{flow_temperature_in_celsius!r}."
            )
        return eta

    @classmethod
    def defrost_sizing_margin(
        cls,
        *,
        group_id: int,
        heating_reference_temperature_in_celsius: float,
        flow_temperature_in_celsius: float,
        relative_humidity_in_percent: float = DESIGN_RELATIVE_HUMIDITY_IN_PERCENT,
        pressure_in_pascal: float = STANDARD_ATMOSPHERIC_PRESSURE_IN_PASCAL,
    ) -> float:
        """Return the design-point defrost sizing multiplier ``1 / eta_defrost``, dimensionless.

        Only air/water machines (device groups 1 and 4, :attr:`HeatSourceType.AIR`) frost and defrost; brine/water
        (groups 2 and 5) and water/water (groups 3 and 6) machines always return 1.0. For an air/water machine at a
        design outdoor temperature at or above 5 °C (frost-free climate), the multiplier is also 1.0. Inside the frost
        band it is strictly above 1.0 (e.g. 1.0673 at -7 °C / W52, 1.1039 at -3 °C / W45) so that sizing the rated
        defrost-free capacity by this factor leaves the machine's net integrated design-point capacity equal to the
        building's design heating load.

        Args:
            group_id: The heat pump's device group (1 to 6).
            heating_reference_temperature_in_celsius: Outside design temperature, in °C.
            flow_temperature_in_celsius: Rated condenser outlet temperature, in °C.
            relative_humidity_in_percent: Design frosting relative humidity, in %.
            pressure_in_pascal: Station atmospheric pressure, in Pa.

        Returns:
            The defrost sizing multiplier (>= 1.0).

        Raises:
            ValueError: If ``group_id`` is not 1 to 6 or the air/water integrated capacity inputs are invalid.
        """
        if CarnotEfficiencyCop.source_type_of(group_id) is not HeatSourceType.AIR:
            return 1.0
        return 1.0 / cls.integrated_capacity_factor(
            outdoor_temperature_in_celsius=heating_reference_temperature_in_celsius,
            flow_temperature_in_celsius=flow_temperature_in_celsius,
            relative_humidity_in_percent=relative_humidity_in_percent,
            pressure_in_pascal=pressure_in_pascal,
        )

    @classmethod
    def sized_thermal_output_power_in_watt(
        cls,
        *,
        heating_load_in_watt: float,
        group_id: int,
        heating_reference_temperature_in_celsius: float,
        flow_temperature_in_celsius: float,
    ) -> float:
        """Return the rated thermal output power covering ``heating_load_in_watt`` under design-point defrosting, in W.

        Applies :meth:`defrost_sizing_margin` to the building's design heating load: air/water units inside the frost
        band are upsized by ``1 / eta_defrost`` so their net integrated capacity at the design point equals the design
        load; brine/water, water/water and frost-free-climate units receive the building heating load unchanged.

        Args:
            heating_load_in_watt: Building design heating load, in W.
            group_id: The heat pump's device group (1 to 6).
            heating_reference_temperature_in_celsius: Outside design temperature, in °C.
            flow_temperature_in_celsius: Rated condenser outlet temperature, in °C.

        Returns:
            The rated thermal output power, in W.

        Raises:
            ValueError: If ``heating_load_in_watt`` is not finite and positive, or the defrost inputs are invalid.
        """
        if not (math.isfinite(heating_load_in_watt) and heating_load_in_watt > 0.0):
            raise ValueError(
                f"A building heating load must be a finite power above 0 W, got {heating_load_in_watt!r} W."
            )
        return heating_load_in_watt * cls.defrost_sizing_margin(
            group_id=group_id,
            heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius,
            flow_temperature_in_celsius=flow_temperature_in_celsius,
        )

    #: Provenance note attached to ``MoreAdvancedHeatPumpHPLibConfig.set_thermal_output_power_in_watt``.
    THERMAL_OUTPUT_POWER_LAW_NOTE: ClassVar[str] = (
        "building heating load divided by the air/water design-point defrost capacity-retention factor "
        "(AirSourceDefrost.integrated_capacity_factor at EN 14511-2 A2 humidity 84 % RH and 101325 Pa); "
        "1.0 for brine/water and water/water heat pumps or design temperatures >= 5 °C"
    )

    #: Sizing law of ``MoreAdvancedHeatPumpHPLibConfig.set_thermal_output_power_in_watt``: building heating load
    #: divided by the air/water design-point defrost capacity-retention factor (1.0 for liquid sources or >= 5 °C).
    THERMAL_OUTPUT_POWER_LAW: ClassVar[SizingLaw] = law(
        lambda ctx, own: AirSourceDefrost.sized_thermal_output_power_in_watt(
            heating_load_in_watt=float(ctx.one("heating_load_in_watt")),
            group_id=int(own.value_of("group_id")),
            heating_reference_temperature_in_celsius=float(own.value_of("heating_reference_temperature_in_celsius")),
            flow_temperature_in_celsius=float(own.value_of("flow_temperature_in_celsius")),
        ),
        reads=(Size.HEATING_LOAD_IN_WATT,),
        fields=("group_id", "heating_reference_temperature_in_celsius", "flow_temperature_in_celsius"),
        description=(
            "building heating load (W) divided by the air/water design-point defrost capacity-retention factor "
            "(1.0 for brine/water and water/water heat pumps or design temperatures at or above 5 °C)"
        ),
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

    The heating operation keeps ``1 - share_of_running_time`` of its heat, electricity and flows. Cooling in the rest of
    a long hot-water step keeps all of its own, since the machine defrosts only while it heats. The reverse cycle
    runs ``share_of_step`` of the step: its space-heating loop carries the melt heat out of the water at the nominal
    flow, and its compressor electricity sits on the space-heating electricity, beside the heat it moves, in a
    space-heating and in a hot-water step alike (decision 3 of the heat-pump model rework: the defrost heat comes from
    the buffer). Each outlet follows from the heat and the flow of its circuit, so the loop still books exactly the
    heat its water carries. The COP is the step's net heat over its heating electricity, 0 where the draw exceeds the
    heat; the EER, the cooling EER, is the operation's. Every other field is the operation's. For example, a whole
    60 s step of defrost at 4787 W and 0.333 kg/s publishes an outlet 3.44 K below the space-heating return, 738 W of
    compressor electricity and a COP of 0.

    Args:
        operation: The defrost-free step at the frost-derated capacity and COP.
        contribution: What this step defrosts.
        nominal_mass_flow_in_kg_per_second: The secondary pump's nominal flow, in kg/s, above 0.
        space_heating_return_temperature_in_celsius: The space-heating circuit's return, in °C.
        hot_water_return_temperature_in_celsius: The hot-water circuit's return, in °C.

    Returns:
        The blended step.

    Raises:
        ValueError: If the nominal flow is not positive or a share lies outside 0 to 1.
    """
    share = contribution.share_of_step
    if not 0.0 <= share <= 1.0 or not 0.0 <= contribution.share_of_running_time <= 1.0:
        raise ValueError(
            f"A defrost share of a step and of its running time lie from 0 to 1, got {share!r} and "
            f"{contribution.share_of_running_time!r}."
        )
    if not nominal_mass_flow_in_kg_per_second > 0.0:
        raise ValueError(f"A defrost needs a nominal flow above 0 kg/s, got {nominal_mass_flow_in_kg_per_second!r} kg/s.")
    if share == 0.0:
        return operation
    heating_share = 1.0 - contribution.share_of_running_time
    space_heating_circuit_share = 1.0 if operation.cools else heating_share
    thermal_space_heating_in_watt = (
        space_heating_circuit_share * operation.thermal_power_space_heating_in_watt - contribution.heat_drawn_from_circuit_in_watt
    )
    thermal_hot_water_in_watt = heating_share * operation.thermal_power_hot_water_in_watt
    mass_flow_space_heating = (
        space_heating_circuit_share * operation.mass_flow_space_heating_in_kg_per_second + share * nominal_mass_flow_in_kg_per_second
    )
    mass_flow_hot_water = heating_share * operation.mass_flow_hot_water_in_kg_per_second
    electrical_space_heating = heating_share * operation.electrical_power_space_heating_in_watt + contribution.electrical_power_in_watt
    electrical_hot_water = heating_share * operation.electrical_power_hot_water_in_watt
    electrical_heating_rod = heating_share * operation.electrical_power_heating_rod_in_watt
    heating_electricity_in_watt = electrical_space_heating + electrical_hot_water + electrical_heating_rod
    net_heat_in_watt = thermal_space_heating_in_watt + thermal_hot_water_in_watt
    if operation.cools:
        net_heat_in_watt -= operation.thermal_power_space_heating_in_watt
    brine_pump_for_cooling_in_watt = operation.brine_pump_electrical_power_for_cooling_in_watt
    return dataclasses.replace(
        operation,
        thermal_power_space_heating_in_watt=thermal_space_heating_in_watt,
        thermal_power_hot_water_in_watt=thermal_hot_water_in_watt,
        electrical_power_space_heating_in_watt=electrical_space_heating,
        electrical_power_hot_water_in_watt=electrical_hot_water,
        electrical_power_brine_pump_in_watt=(
            heating_share * (operation.electrical_power_brine_pump_in_watt - brine_pump_for_cooling_in_watt) + brine_pump_for_cooling_in_watt
        ),
        electrical_power_heating_rod_in_watt=electrical_heating_rod,
        cop=net_heat_in_watt / heating_electricity_in_watt if heating_electricity_in_watt > 0.0 and net_heat_in_watt > 0.0 else 0.0,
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
        defrost_heat_to_ambient_in_watt=contribution.heat_drawn_from_circuit_in_watt + contribution.electrical_power_in_watt,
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
