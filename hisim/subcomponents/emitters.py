"""Emitter design points shared by the heating curve and the heat-distribution system.

An emitter (floor heating, low-temperature radiators or standard radiators) is characterised by its design-day
supply and return temperatures and its EN 442-2 exponent. :class:`EmitterDesign` holds the lookup table, log-mean
excess temperature and room-temperature rating conversion used by both components.
"""

import math
from dataclasses import dataclass
from typing import ClassVar, assert_never

from hisim import loadtypes as lt
from hisim.subcomponents.base import Subcomponent


@dataclass(frozen=True, kw_only=True)
class EmitterDesign(Subcomponent):
    """The design point of an emitter: its supply and return temperatures on the coldest day, and its exponent.

    The emitter is what hands the circuit's heat to the room: a floor heating or a radiator. At the heating reference
    temperature (the design day) it runs at its maximal supply and return temperatures; on milder days the heating
    curve lowers the supply along the emitter's exponent. The temperatures follow the emitter type and the generator's
    design-supply class (:meth:`for_type_and_class`), the exponent the type alone. For example, a floor heating is
    designed for 35 °C supply and 28 °C return with the exponent 1.1, a radiator under a boiler for 70 °C and 55 °C
    and under a heat pump for 55 °C and 45 °C, both with 1.3.

    Args:
        maximal_supply_temperature_in_celsius: The supply temperature on the design day, in °C.
        maximal_return_temperature_in_celsius: The return temperature on the design day, in °C.
        exponent: The emitter exponent of its heat output over the temperature difference to the room, dimensionless.
    """

    #: The installer's margin on an emitter's size and on the heating curve, dimensionless. An emitter sized to its
    #: house gives this factor times the building's heating load in the house's own room at its design supply
    #: and return, and the heating curve scales its load fraction by the building's heating load over that heat
    #: (:meth:`rating_for_room_in_watt`) times this factor. For a new emitter the two cancel on the design day, so the
    #: curve reaches exactly its design supply with 10 % emitter heat in reserve at any room set temperature;
    #: an emitter with a written rating, such as radiators kept from before a renovation, keeps the margin on the curve
    #: alone. Source: owner decisions D3 and D5 of 2026-11-03, amended 2026-11-07 (the margin on the emitter size as
    #: well as on the curve, as installers size new emitters) and 2026-12-08 (sized and scaled for the room's set
    #: temperature).
    EMITTER_SIZING_MARGIN: ClassVar[float] = 1.1
    #: The room temperature of an emitter's rating, in °C: the standard rating conditions of EN 442-2 (air at 20 °C).
    #: A rating ``Q_n`` is the heat at the emitters' design supply and return in a room at this temperature.
    DESIGN_ROOM_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 20.0

    maximal_supply_temperature_in_celsius: float
    maximal_return_temperature_in_celsius: float
    exponent: float

    def __post_init__(self) -> None:
        """Refuse a design point at which the emitter has no rating, or an exponent that is not finite and above 0.

        An emitter is rated in a room at :attr:`DESIGN_ROOM_TEMPERATURE_IN_CELSIUS`, so its water must be warmer than
        that room on the whole way through it: 35/28 °C is a design point, 35/19 °C is not.

        Raises:
            ValueError: If the design return is not above 20 °C and below the design supply, if the supply is not
                finite, or if the exponent is not finite or not above 0.
        """
        rated_room_in_celsius = self.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS
        supply_in_celsius = self.maximal_supply_temperature_in_celsius
        return_in_celsius = self.maximal_return_temperature_in_celsius
        if not rated_room_in_celsius < return_in_celsius < supply_in_celsius < math.inf:
            raise ValueError(
                f"An emitter's design return must lie above its rating's room of {rated_room_in_celsius} °C and below "
                f"its design supply, got {supply_in_celsius!r} / {return_in_celsius!r} °C."
            )
        if not 0.0 < self.exponent < math.inf:
            raise ValueError(f"EmitterDesign.exponent must be finite and above 0, got {self.exponent!r}.")

    @staticmethod
    def exponent_of(*, heat_distribution_system_type: lt.HeatDistributionSystemType) -> float:
        """Return the exponent of an emitter type's heat output over its temperature difference to the room.

        The exponent is the type's, whatever generator feeds the emitter (owner decision D11 of 2026-12-10): floor
        heating 1.1, low-temperature radiators 1.2, radiators 1.3, the values of the heating-system table this
        repository has always used (floor heating 35/28 °C, low-temperature radiators 55/45 °C, radiators 70/55 °C).

        Args:
            heat_distribution_system_type: The emitter type.

        Returns:
            The exponent, dimensionless.
        """
        match heat_distribution_system_type:
            case lt.HeatDistributionSystemType.FLOORHEATING:
                return 1.1
            case lt.HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR:
                return 1.2
            case lt.HeatDistributionSystemType.RADIATOR:
                return 1.3
            case _:
                assert_never(heat_distribution_system_type)

    @classmethod
    def at(
        cls,
        *,
        heat_distribution_system_type: lt.HeatDistributionSystemType,
        maximal_supply_temperature_in_celsius: float,
        maximal_return_temperature_in_celsius: float,
    ) -> "EmitterDesign":
        """Return the design point of an emitter type at a stated supply and return, with the type's exponent.

        The heating curve and the distribution system build their design point this way from the two temperatures the
        heat-distribution controller contributes, so neither learns why the design point is what it is. For example,
        radiators at a supply of 55 °C and a return of 45 °C have the exponent 1.3.

        Args:
            heat_distribution_system_type: The emitter type, which gives the exponent (:meth:`exponent_of`).
            maximal_supply_temperature_in_celsius: The supply temperature on the design day, in °C.
            maximal_return_temperature_in_celsius: The return temperature on the design day, in °C.

        Returns:
            The design point.
        """
        return cls(
            maximal_supply_temperature_in_celsius=float(maximal_supply_temperature_in_celsius),
            maximal_return_temperature_in_celsius=float(maximal_return_temperature_in_celsius),
            exponent=cls.exponent_of(heat_distribution_system_type=heat_distribution_system_type),
        )

    @classmethod
    def for_type_and_class(
        cls, *, heat_distribution_system_type: lt.HeatDistributionSystemType, design_supply_class: lt.DesignSupplyClass
    ) -> "EmitterDesign":
        """Return the design point of an emitter type under a generator of a design-supply class.

        The table of owner decision D11 of 2026-12-10, supply/return on the design day in a 20 °C room (EN 442-2):

        ========================== ============== ===============
        emitter                    CONVENTIONAL   LOW_TEMPERATURE
        ========================== ============== ===============
        radiators                  70/55 °C       55/45 °C
        low-temperature radiators  55/45 °C       45/35 °C
        floor heating              35/28 °C       35/28 °C
        ========================== ============== ===============

        A boiler or district heating is ``CONVENTIONAL``, a heat pump ``LOW_TEMPERATURE``
        (:class:`hisim.loadtypes.DesignSupplyClass`). For example, radiators under a heat pump are 55/45 °C with the
        exponent 1.3. The exponent is the type's (:meth:`exponent_of`). Sources: SEAI DEAP heat-pump defaults
        (radiators 55 °C, underfloor 35 °C); German practice (70/55 °C for condensing boilers, 35/28 °C floor heating).

        Args:
            heat_distribution_system_type: The emitter type.
            design_supply_class: The design-supply class of the generator the emitters are designed for.

        Returns:
            Its design point.
        """
        match heat_distribution_system_type, design_supply_class:
            case lt.HeatDistributionSystemType.FLOORHEATING, _:
                supply_in_celsius, return_in_celsius = 35.0, 28.0
            case lt.HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, lt.DesignSupplyClass.CONVENTIONAL:
                supply_in_celsius, return_in_celsius = 55.0, 45.0
            case lt.HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, lt.DesignSupplyClass.LOW_TEMPERATURE:
                supply_in_celsius, return_in_celsius = 45.0, 35.0
            case lt.HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.CONVENTIONAL:
                supply_in_celsius, return_in_celsius = 70.0, 55.0
            case lt.HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.LOW_TEMPERATURE:
                supply_in_celsius, return_in_celsius = 55.0, 45.0
            case _:
                raise ValueError(
                    f"No design point for the emitter {heat_distribution_system_type!r} under the design-supply class "
                    f"{design_supply_class!r}."
                )
        return cls.at(
            heat_distribution_system_type=heat_distribution_system_type,
            maximal_supply_temperature_in_celsius=supply_in_celsius,
            maximal_return_temperature_in_celsius=return_in_celsius,
        )

    def log_mean_excess_in_kelvin(self, *, room_temperature_in_celsius: float) -> float:
        """Return the log-mean excess of the design supply and return over a room, ``ΔT_lm,n``, in K.

        The excess is the water's temperature above the room's; the log-mean excess of a supply excess ``θ_sup`` and a
        return excess ``θ_ret`` is ``(θ_sup - θ_ret) / ln(θ_sup / θ_ret)`` (EN 442-2). For example, 70/55 °C radiators
        in a 20 °C room have 42.06 K, in a 22 °C room 40.03 K.

        Args:
            room_temperature_in_celsius: The room temperature, in °C.

        Returns:
            The log-mean excess, in K, above 0.

        Raises:
            ValueError: If the design return is not above the room, where the log-mean excess is undefined: a floor
                heating returning at 28 °C cannot heat a room at 28 °C.
        """
        supply_excess_in_kelvin = self.maximal_supply_temperature_in_celsius - room_temperature_in_celsius
        return_excess_in_kelvin = self.maximal_return_temperature_in_celsius - room_temperature_in_celsius
        if not return_excess_in_kelvin > 0.0:
            raise ValueError(
                f"An emitter's design return must lie above the room of {room_temperature_in_celsius} °C, got a "
                f"return of {self.maximal_return_temperature_in_celsius} °C."
            )
        return (supply_excess_in_kelvin - return_excess_in_kelvin) / math.log(
            supply_excess_in_kelvin / return_excess_in_kelvin
        )

    def rating_for_room_in_watt(
        self, *, rating_in_watt: float, rated_room_temperature_in_celsius: float, room_temperature_in_celsius: float
    ) -> float:
        """Return the heat an emitter gives at its design supply and return in one room, from its heat in another, in W.

        By the characteristic equation of EN 442-2 the heat at the same supply and return follows the log-mean excess
        to the power of the exponent: ``Q = Q_rated * (ΔT_lm,n(T_room) / ΔT_lm,n(T_rated)) ** n``. From a catalogue
        rating at :attr:`DESIGN_ROOM_TEMPERATURE_IN_CELSIUS` it gives the emitter's heat in the house's own room, and
        back. For example, floor heating 35/28 °C rated 7,000 W at 20 °C gives 5,574 W in a 22 °C room, and 7,000 W
        in a 22 °C room needs a rating of 8,790 W. Between equal rooms it returns the heat unchanged, so nothing moves
        at 20 °C.

        Args:
            rating_in_watt: The heat at the design supply and return in the rated room, in W.
            rated_room_temperature_in_celsius: The room temperature of that heat, in °C.
            room_temperature_in_celsius: The room temperature to convert to, in °C.

        Returns:
            The heat at the design supply and return in the room, in W.

        Raises:
            ValueError: If either room is not below the design return (:meth:`log_mean_excess_in_kelvin`).
        """
        return float(
            rating_in_watt
            * (
                self.log_mean_excess_in_kelvin(room_temperature_in_celsius=room_temperature_in_celsius)
                / self.log_mean_excess_in_kelvin(room_temperature_in_celsius=rated_room_temperature_in_celsius)
            )
            ** self.exponent
        )
