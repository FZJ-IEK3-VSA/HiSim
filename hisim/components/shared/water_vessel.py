"""The shape of an upright water tank and the heat loss of a new space-heating buffer by its volume."""

import math
from typing import ClassVar

from hisim import hydronics
from hisim.config import SizingLaw, law


class WaterVessel:
    """The cylinder HiSim's tanks are, four times as high as its radius."""

    @staticmethod
    def cross_section_in_m2(volume_in_liter: float) -> float:
        """Return the area of the tank's bottom, which is also that of its top, in m²; 500 l have 0.366 m².

        Args:
            volume_in_liter: The tank's volume, in l.

        Returns:
            The area, in m².

        Raises:
            NonPositiveHeatCapacityError: If the volume is not finite and above 0 l.
        """
        if not (math.isfinite(volume_in_liter) and volume_in_liter > 0.0):
            raise hydronics.NonPositiveHeatCapacityError(f"A water tank's volume is finite and above 0 l, got {volume_in_liter!r} l.")
        # volume = pi r² h = 4 pi r³
        radius_in_m = math.pow(volume_in_liter / hydronics.UnitConversion.LITERS_PER_CUBIC_METER / (4.0 * math.pi), 1.0 / 3.0)
        return math.pi * radius_in_m * radius_in_m

    @classmethod
    def surface_in_m2(cls, volume_in_liter: float) -> float:
        """Return the surface of a tank with both its ends, in m²; 500 l have 3.66 m².

        Args:
            volume_in_liter: The tank's volume, in l.

        Returns:
            The surface, in m².

        Raises:
            NonPositiveHeatCapacityError: If the volume is not finite and above 0 l.
        """
        # side = 2 pi r h = 8 pi r², and both ends
        return 10.0 * cls.cross_section_in_m2(volume_in_liter)


class BufferHeatLoss:
    """What a space-heating buffer loses when its file states nothing: the most a new tank may lose in the EU.

    Since 26 September 2017 "the standing loss S of hot water storage tanks with storage volume V, expressed in litres,
    shall not exceed the following limit: 16,66 + 8,33 · V^0,4 Watts" (Regulation (EU) No 814/2013, Annex II, point 2.1,
    http://data.europa.eu/eli/reg/2013/814/oj). Article 2(13) counts the tanks for space heating in. The loss is measured with
    water of 65 °C in a room of 20 °C and divided "by 45 (Tstore = 65 °C, Tambient = 20 °C) to arrive at a value in W/K"
    (Communication 2014/C 207/03, point 4.9(a)).

    Usual buffers of 400 to 1000 l lose 69 to 99 % of the limit by their data sheets: Viessmann Vitocell 100-E 400 l 75 W
    and 750 l 94 W, Stiebel Eltron SBP 700 E 720 l 91 W, TWL EP 500 475 l 98 W, Solarbayer P8 480 l 109 W and 887 l 141 W.
    The best insulated ones, label A, lose 47 to 48 %: Solarbayer SLS Plus 489 l 55 W, 801 l 64 W and 934 l 70 W.
    The limit is taken because the test leaves out the pipes connected in a house, which lose heat too. A buffer from before
    2017 can lose more; its file states the value. The regulation ends at 2000 l; above, the formula is continued and
    is no upper bound any more: a tank of 4997 l on the market (Solarbayer SLS) loses 293 W, 9 % more than the formula gives.
    """

    LIMIT_AT_NO_VOLUME_IN_WATT: ClassVar[float] = 16.66
    LIMIT_PER_LITER_TO_THE_EXPONENT_IN_WATT: ClassVar[float] = 8.33
    EXPONENT: ClassVar[float] = 0.4
    TEST_TEMPERATURE_DIFFERENCE_IN_KELVIN: ClassVar[float] = 45.0

    #: The sizing law of both buffer models, which reads the volume of the same configuration.
    LAW: ClassVar[SizingLaw] = law(
        lambda _ctx, own: BufferHeatLoss.heat_transfer_coefficient_in_watt_per_m2_per_kelvin(own.value_of("volume_heating_water_storage_in_liter")),
        reads=(),
        fields=("volume_heating_water_storage_in_liter",),
        description=(
            f"the largest loss of a new tank by Regulation (EU) No 814/2013, ({LIMIT_AT_NO_VOLUME_IN_WATT} + {LIMIT_PER_LITER_TO_THE_EXPONENT_IN_WATT}"
            f" * volume_heating_water_storage_in_liter^{EXPONENT}) W, divided by {TEST_TEMPERATURE_DIFFERENCE_IN_KELVIN:g} K and the tank's surface"
        ),
    )

    @classmethod
    def heat_transfer_coefficient_in_watt_per_m2_per_kelvin(cls, volume_in_liter: float) -> float:
        """Return the largest loss of a new tank per m² of its surface and kelvin, in W/(m² K).

        For example, 500 l may lose 116.7 W at 45 K over 3.66 m², which is 0.708 W/(m² K).

        Args:
            volume_in_liter: The tank's volume, in l.

        Returns:
            The heat transfer coefficient, in W/(m² K).

        Raises:
            NonPositiveHeatCapacityError: If the volume is not finite and above 0 l.
        """
        surface_in_m2 = WaterVessel.surface_in_m2(volume_in_liter)
        standing_loss_in_watt = cls.LIMIT_AT_NO_VOLUME_IN_WATT + cls.LIMIT_PER_LITER_TO_THE_EXPONENT_IN_WATT * math.pow(volume_in_liter, cls.EXPONENT)
        return standing_loss_in_watt / (cls.TEST_TEMPERATURE_DIFFERENCE_IN_KELVIN * surface_in_m2)
