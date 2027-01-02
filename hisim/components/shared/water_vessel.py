"""The surface of an upright water tank and the heat loss of a new space-heating buffer by its volume."""

import math
from typing import ClassVar


class WaterVessel:
    """The cylinder HiSim's tanks are, four times as high as its radius."""

    @staticmethod
    def surface_in_m2(volume_in_liter: float) -> float:
        """Return the surface of a tank with both its ends, in m²; 500 l have 3.66 m².

        Args:
            volume_in_liter: The tank's volume, in l.

        Returns:
            The surface, in m².

        Raises:
            ValueError: If the volume is not above 0 l.
        """
        if not volume_in_liter > 0.0:
            raise ValueError(f"A water tank's volume is above 0 l, got {volume_in_liter!r} l.")
        # volume = pi r² h = 4 pi r³, surface = 2 pi r h + 2 pi r² = 10 pi r²
        radius_in_m = math.pow(volume_in_liter * 1e-3 / (4.0 * math.pi), 1.0 / 3.0)
        return 10.0 * math.pi * radius_in_m**2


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

    @classmethod
    def standing_loss_in_watt(cls, volume_in_liter: float) -> float:
        """Return the largest standing loss of a new tank at 45 K above its surroundings, in W; 500 l may lose 116.7 W.

        Args:
            volume_in_liter: The tank's volume, in l.

        Returns:
            The standing loss, in W.
        """
        return cls.LIMIT_AT_NO_VOLUME_IN_WATT + cls.LIMIT_PER_LITER_TO_THE_EXPONENT_IN_WATT * math.pow(volume_in_liter, cls.EXPONENT)

    @classmethod
    def heat_transfer_coefficient_in_watt_per_m2_per_kelvin(cls, volume_in_liter: float) -> float:
        """Return that loss per m² of the tank's surface and kelvin, in W/(m² K), rounded to 4 decimals; 0.7084 for 500 l.

        Args:
            volume_in_liter: The tank's volume, in l.

        Returns:
            The heat transfer coefficient, in W/(m² K).
        """
        surface_in_m2 = WaterVessel.surface_in_m2(volume_in_liter)
        return round(cls.standing_loss_in_watt(volume_in_liter) / (cls.TEST_TEMPERATURE_DIFFERENCE_IN_KELVIN * surface_in_m2), 4)
