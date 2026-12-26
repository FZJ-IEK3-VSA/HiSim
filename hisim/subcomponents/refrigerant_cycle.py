"""The Carnot law of a refrigerant cycle between a cooled and a heated air, which the air conditioner follows."""

import math
from typing import ClassVar

from hisim.subcomponents.base import Subcomponent


class RefrigerantCycle(Subcomponent):
    """The efficiency of a machine that pumps heat from one air to another with a refrigerant.

    The refrigerant evaporates at a temperature below the air it cools and condenses at one above the air it heats. Each
    distance is an approach, in K, and the condensing minus the evaporating temperature is the refrigerant lift. The
    machine reaches a constant share of the efficiency a loss-free Carnot cycle has over that lift. For example, a unit
    that cools a room at 27 °C with 35 °C outdoors, approaches of 12 K and 10 K and a share of 0.390421 lifts the
    refrigerant by 30 K and draws 1 W of electricity for 3.75 W of cooling.
    """

    #: Thermodynamic temperature of 0 °C, in K, by the definition of the kelvin and the degree Celsius.
    ZERO_CELSIUS_IN_KELVIN: ClassVar[float] = 273.15

    @staticmethod
    def check_parameters(
        *,
        eta_carnot: float,
        evaporator_approach_in_kelvin: float,
        condenser_approach_in_kelvin: float,
        minimal_refrigerant_lift_in_kelvin: float,
    ) -> None:
        """Raise if a parameter of the Carnot law is outside its domain.

        The domain is: ``eta_carnot`` in (0, 1], both approaches finite and not negative, the minimum lift finite and
        positive. For example, ``minimal_refrigerant_lift_in_kelvin=float("nan")`` raises, because ``max(lift, nan)``
        returns the lift and so would drop the clamp and let the efficiency turn negative. The configurations and the law
        call this, so they cannot check different domains.

        Args:
            eta_carnot: Dimensionless share of the Carnot efficiency the machine reaches.
            evaporator_approach_in_kelvin: Cooled air minus evaporating refrigerant temperature, in K.
            condenser_approach_in_kelvin: Condensing refrigerant minus heated air temperature, in K.
            minimal_refrigerant_lift_in_kelvin: Smallest refrigerant lift the law is evaluated at, in K.

        Raises:
            ValueError: If a parameter is NaN, infinite or outside its domain; the message names it and its value.
        """
        if not math.isfinite(eta_carnot) or not 0.0 < eta_carnot <= 1.0:
            raise ValueError(f"eta_carnot is a share of the Carnot EER in (0, 1], not {eta_carnot}.")
        if not math.isfinite(evaporator_approach_in_kelvin) or evaporator_approach_in_kelvin < 0.0:
            raise ValueError(f"The evaporator approach must be finite and not negative, not {evaporator_approach_in_kelvin} K.")
        if not math.isfinite(condenser_approach_in_kelvin) or condenser_approach_in_kelvin < 0.0:
            raise ValueError(f"The condenser approach must be finite and not negative, not {condenser_approach_in_kelvin} K.")
        if not math.isfinite(minimal_refrigerant_lift_in_kelvin) or minimal_refrigerant_lift_in_kelvin <= 0.0:
            raise ValueError(
                f"The minimum refrigerant lift must be finite and positive, not {minimal_refrigerant_lift_in_kelvin} K."
            )

    @staticmethod
    def refrigerant_lift_in_kelvin(
        *,
        cooled_air_temperature_in_celsius: float,
        heated_air_temperature_in_celsius: float,
        evaporator_approach_in_kelvin: float,
        condenser_approach_in_kelvin: float,
    ) -> float:
        """Return the condensing minus the evaporating refrigerant temperature, in K, before the minimum-lift clamp.

        For example, approaches of 10 K and 12 K give 35 + 10 - (27 - 12) = 30 K for a room at 27 °C cooled into 35 °C
        outdoor air, 0 K for one at 24 °C cooled into 2 °C, and a negative lift below that.

        Args:
            cooled_air_temperature_in_celsius: The air the evaporator takes heat from, in °C: indoors while cooling.
            heated_air_temperature_in_celsius: The air the condenser gives heat to, in °C: outdoors while cooling.
            evaporator_approach_in_kelvin: Cooled air minus evaporating refrigerant temperature, in K.
            condenser_approach_in_kelvin: Condensing refrigerant minus heated air temperature, in K.

        Returns:
            The unclamped refrigerant lift, in K; it may be zero or negative.
        """
        condenser_temperature_in_celsius = heated_air_temperature_in_celsius + condenser_approach_in_kelvin
        evaporator_temperature_in_celsius = cooled_air_temperature_in_celsius - evaporator_approach_in_kelvin
        return condenser_temperature_in_celsius - evaporator_temperature_in_celsius

    @staticmethod
    def energy_efficiency_ratio(
        *,
        indoor_air_temperature_in_celsius: float,
        outdoor_air_temperature_in_celsius: float,
        evaporator_approach_in_kelvin: float,
        condenser_approach_in_kelvin: float,
        eta_carnot: float,
        minimal_refrigerant_lift_in_kelvin: float,
    ) -> float:
        """Return the dimensionless cooling EER of a Carnot cycle between the refrigerant temperatures.

        An EER is cooling power divided by electrical power. While the unit cools, the evaporator is colder than the
        indoor air by its approach and the condenser warmer than the outdoor air by its approach; the lift between them
        is held at ``minimal_refrigerant_lift_in_kelvin`` when the air temperatures would make it smaller. For example,
        approaches of 12 K and 10 K and a share of 0.390421 give 3.75 at 35 °C outdoors and 27 °C indoors.

        Args:
            indoor_air_temperature_in_celsius: Indoor air dry-bulb temperature, in °C.
            outdoor_air_temperature_in_celsius: Outdoor air dry-bulb temperature, in °C.
            evaporator_approach_in_kelvin: Indoor air minus evaporating refrigerant temperature, in K.
            condenser_approach_in_kelvin: Condensing refrigerant minus outdoor air temperature, in K.
            eta_carnot: Dimensionless share of the Carnot EER the machine reaches, in (0, 1].
            minimal_refrigerant_lift_in_kelvin: Smallest refrigerant lift the law is evaluated at, in K.

        Returns:
            The dimensionless energy efficiency ratio.

        Raises:
            ValueError: If a parameter is NaN, infinite or outside its domain (:meth:`check_parameters`), or if the
                evaporator is not above absolute zero.
        """
        RefrigerantCycle.check_parameters(
            eta_carnot=eta_carnot,
            evaporator_approach_in_kelvin=evaporator_approach_in_kelvin,
            condenser_approach_in_kelvin=condenser_approach_in_kelvin,
            minimal_refrigerant_lift_in_kelvin=minimal_refrigerant_lift_in_kelvin,
        )
        evaporator_temperature_in_kelvin = (
            indoor_air_temperature_in_celsius - evaporator_approach_in_kelvin + RefrigerantCycle.ZERO_CELSIUS_IN_KELVIN
        )
        if evaporator_temperature_in_kelvin <= 0.0:
            raise ValueError(f"The evaporator temperature must be above 0 K, not {evaporator_temperature_in_kelvin} K.")
        lift_in_kelvin = max(
            RefrigerantCycle.refrigerant_lift_in_kelvin(
                cooled_air_temperature_in_celsius=indoor_air_temperature_in_celsius,
                heated_air_temperature_in_celsius=outdoor_air_temperature_in_celsius,
                evaporator_approach_in_kelvin=evaporator_approach_in_kelvin,
                condenser_approach_in_kelvin=condenser_approach_in_kelvin,
            ),
            minimal_refrigerant_lift_in_kelvin,
        )
        return eta_carnot * evaporator_temperature_in_kelvin / lift_in_kelvin

    @staticmethod
    def coefficient_of_performance(
        *,
        indoor_air_temperature_in_celsius: float,
        outdoor_air_temperature_in_celsius: float,
        evaporator_approach_in_kelvin: float,
        condenser_approach_in_kelvin: float,
        eta_carnot: float,
        minimal_refrigerant_lift_in_kelvin: float,
    ) -> float:
        """Return the dimensionless heating COP of a Carnot cycle between the refrigerant temperatures.

        A COP is heating power divided by electrical power. While the unit heats, the two coils change places: the
        evaporator is colder than the outdoor air and the condenser warmer than the indoor air, each by its approach. For
        example, approaches of 12 K and 10 K and a share of 0.5 give 0.5 * 303.15 K / 35 K = 4.33 at 7 °C outdoors and
        20 °C indoors.

        Args:
            indoor_air_temperature_in_celsius: Indoor air dry-bulb temperature, in °C.
            outdoor_air_temperature_in_celsius: Outdoor air dry-bulb temperature, in °C.
            evaporator_approach_in_kelvin: Outdoor air minus evaporating refrigerant temperature, in K.
            condenser_approach_in_kelvin: Condensing refrigerant minus indoor air temperature, in K.
            eta_carnot: Dimensionless share of the Carnot COP the machine reaches, in (0, 1].
            minimal_refrigerant_lift_in_kelvin: Smallest refrigerant lift the law is evaluated at, in K.

        Returns:
            The dimensionless coefficient of performance.

        Raises:
            ValueError: If a parameter is NaN, infinite or outside its domain (:meth:`check_parameters`), or if the
                condenser is not above absolute zero.
        """
        RefrigerantCycle.check_parameters(
            eta_carnot=eta_carnot,
            evaporator_approach_in_kelvin=evaporator_approach_in_kelvin,
            condenser_approach_in_kelvin=condenser_approach_in_kelvin,
            minimal_refrigerant_lift_in_kelvin=minimal_refrigerant_lift_in_kelvin,
        )
        condenser_temperature_in_kelvin = (
            indoor_air_temperature_in_celsius + condenser_approach_in_kelvin + RefrigerantCycle.ZERO_CELSIUS_IN_KELVIN
        )
        if condenser_temperature_in_kelvin <= 0.0:
            raise ValueError(f"The condenser temperature must be above 0 K, not {condenser_temperature_in_kelvin} K.")
        lift_in_kelvin = max(
            RefrigerantCycle.refrigerant_lift_in_kelvin(
                cooled_air_temperature_in_celsius=outdoor_air_temperature_in_celsius,
                heated_air_temperature_in_celsius=indoor_air_temperature_in_celsius,
                evaporator_approach_in_kelvin=evaporator_approach_in_kelvin,
                condenser_approach_in_kelvin=condenser_approach_in_kelvin,
            ),
            minimal_refrigerant_lift_in_kelvin,
        )
        return eta_carnot * condenser_temperature_in_kelvin / lift_in_kelvin
