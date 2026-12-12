"""The compressor's control type, EN 14825's cycling term of a rating and the loss of one start.

:class:`CompressorControl` says how a compressor follows a load below its capacity. :class:`PartLoadRating`
carries that choice into :class:`~.seasonal_cop.StandardizedSeasonalCop`, whose mild bins lose efficiency to
cycling. :class:`En14825Cycling` holds the standard's degradation coefficient, its cycling test and the start-up
loss the test's whole deficit implies, which the heat pump component books for every start.
"""

from dataclasses import dataclass
from enum import Enum, unique
from typing import ClassVar, Dict, Optional


@unique
class CompressorControl(str, Enum):
    """How the heat pump's compressor follows a load below its capacity: by its speed, or by switching on and off.

    INVERTER:
    A speed-controlled compressor. It modulates its thermal power down to a minimum output, about a quarter of its
    rated capacity, and cycles only below it. The default for an air/water machine.

    ON_OFF:
    A fixed-speed compressor. It has no modulation range: it runs at its capacity whenever it runs and cycles at every
    load below it. The default for a brine/water and a water/water machine.

    The defaults by source type follow the manufacturers' ranges: the residential air/water units of Bosch, Viessmann,
    Vaillant and Daikin are inverter units, while brine/water units are commonly on/off (owner decision of 2026-10-21
    for the heat-pump model rework). Every member carries its own name as its value, so a configuration spells it out.
    """

    INVERTER = "INVERTER"
    ON_OFF = "ON_OFF"


class En14825Cycling:
    """EN 14825:2022's cycling degradation coefficient and the start-up loss one of its test cycles implies.

    Cdh is the standard's degradation coefficient for a machine that cycles below its minimum output: 0.9, the
    standard's default where a manufacturer has not measured it (EHPA testing regulation for air/water heat pumps
    v2.4a), for an on/off machine, and 1.0 for an inverter, which the standard treats as lossless at part load
    (:class:`CompressorControl`). HiSim applies Cdh only inside the EN 14825 rating, never to a simulated step:
    a simulation resolves its cycles explicitly and books :attr:`START_UP_LOSS_TIME_IN_SECONDS` per start instead.
    """

    #: hplib group 1 (air/water) is an inverter by default; every other group (2 brine/water, 3 water/water and
    #: hplib's on/off groups 4 to 6) is on/off. Owner decision of 2026-10-21 (heat-pump model rework, decision 5).
    INVERTER_HPLIB_GROUP: ClassVar[int] = 1

    #: Cdh by compressor control, dimensionless (EN 14825:2022; the EHPA testing regulation v2.4a for the 0.9).
    DEGRADATION_COEFFICIENT: ClassVar[Dict[CompressorControl, float]] = {
        CompressorControl.INVERTER: 1.0,
        CompressorControl.ON_OFF: 0.9,
    }

    #: On-time of EN 14825's Cdh cycling test, in s: 10 min on and 10 min off, so the test's part-load ratio is 0.5.
    CDH_TEST_CYCLE_ON_TIME_IN_SECONDS: ClassVar[float] = 600.0

    #: Part-load ratio of that test cycle (on-time over cycle time), dimensionless.
    CDH_TEST_PART_LOAD_RATIO: ClassVar[float] = 0.5

    #: The start-up loss of one compressor start as an equivalent time of full-power electricity, in s: 60 s.
    #:
    #: Derivation from the whole deficit of the Cdh test cycle (owner decision of 2026-11-07, rework decision 15).
    #: The test runs t_on = 600 s on and 600 s off, so CR = 0.5 starts per 1200 s cycle. A machine that draws its
    #: full electrical power P_el,nominal for t_on + t_start_loss but only delivers heat for t_on has a cyclic COP of
    #: COP_full * t_on / (t_on + t_start_loss). The rating's own term at that CR is
    #: COP_full * CR / (Cdh * CR + 1 - Cdh). Equating the two and solving for the loss gives
    #:
    #:     t_start_loss = t_on * (1 - Cdh) * (1 - CR) / CR
    #:                 = 600 s * (1 - 0.9) * (1 - 0.5) / 0.5 = 60 s.
    #:
    #: Nothing is subtracted for the simulation's separate start-up ramp: the ramp delays heat at a proportionally
    #: lower electricity draw and so changes neither the electricity per kWh of heat nor a run's total, while this
    #: term is electricity that never becomes heat. Both stay (heat-pump modulation spec, section 4.6).
    START_UP_LOSS_TIME_IN_SECONDS: ClassVar[float] = (
        CDH_TEST_CYCLE_ON_TIME_IN_SECONDS
        * (1.0 - DEGRADATION_COEFFICIENT[CompressorControl.ON_OFF])
        * (1.0 - CDH_TEST_PART_LOAD_RATIO)
        / CDH_TEST_PART_LOAD_RATIO
    )

    @classmethod
    def control_of_group(cls, group_id: int) -> CompressorControl:
        """Return the compressor control a machine of an hplib group has by default.

        Air/water machines (group 1) are inverter units; brine/water (2), water/water (3) and hplib's on/off groups
        (4 to 6) are on/off. For example, group 1 gives ``INVERTER`` and group 2 ``ON_OFF``.

        Args:
            group_id: The machine's hplib group, 1 to 6.

        Returns:
            The compressor control.

        Raises:
            ValueError: If the group is not 1 to 6.
        """
        if group_id not in range(1, 7):
            raise ValueError(f"An hplib heat pump's group is 1 to 6, got {group_id!r}.")
        if group_id == cls.INVERTER_HPLIB_GROUP:
            return CompressorControl.INVERTER
        return CompressorControl.ON_OFF


@dataclass(frozen=True)
class PartLoadRating:
    """The EN 14825 cycling term of one machine: its compressor control and its minimum thermal output.

    An inverter cycles below the configuration's minimum thermal output in W; an on/off unit has no modulation
    range, so the rating uses its full output in the bin instead of any configured minimum. Without a configuration
    the minimum output is ``None`` and the default follows the machine's hplib group. Cdh is 1.0 for an inverter, so
    its cycling term leaves the full-load COP unchanged.

    Args:
        compressor_control: How the compressor follows a load below its capacity.
        minimum_thermal_output_power_in_watt: The machine's lowest modulating thermal power, in W, or ``None``
            when no configuration states it.
    """

    compressor_control: CompressorControl
    minimum_thermal_output_power_in_watt: Optional[float] = None

    @property
    def cycling_degradation_coefficient(self) -> float:
        """Return Cdh of this machine's compressor control, dimensionless."""
        return En14825Cycling.DEGRADATION_COEFFICIENT[self.compressor_control]

    @classmethod
    def default_of_group(cls, group_id: int) -> "PartLoadRating":
        """Return the cycling term of a machine whose configuration states no compressor control or minimum output.

        The rating then uses the machine's full output in the bin as its minimum, which is the on/off rule; for a
        default inverter that changes nothing, because its Cdh of 1.0 leaves the full-load COP unchanged.
        """
        return cls(compressor_control=En14825Cycling.control_of_group(group_id))
