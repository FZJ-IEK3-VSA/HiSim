"""The compressor's control type, EN 14825's cycling term of a rating and the physical start-up phase.

:class:`CompressorControl` says how a compressor follows a load below its capacity, and :class:`CompressorRunningTime`
how long it runs in a step. :class:`PartLoadRating`
carries that choice into :class:`~.seasonal_cop.StandardizedSeasonalCop`, whose bins lose efficiency to cycling
wherever the demand lies below the machine's minimum output. :class:`En14825Cycling` holds the standard's
degradation coefficient for the EN 14825 rating. :class:`StartUpProfile` says how much heat a compressor that has just
started delivers and how much electricity it draws beyond that heat, and :class:`StartUpLossEnergyByMode` keeps that
extra electricity by the mode of the step.
"""

import math
from dataclasses import dataclass
from enum import Enum, unique
from typing import TYPE_CHECKING, ClassVar, Dict, Optional

import numpy as np

from hisim.config import concrete
from hisim.hydronics import MixedNode

if TYPE_CHECKING:
    from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLibConfig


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


class CompressorRunningTime:
    """How long the compressor runs: the one rule for the brine pump, the defrost, hot-water starts and the heating time.

    The compressor modulates down to its minimum output and cycles below it. A hot-water charge does not modulate: it
    runs at the full output for the part-load ratio's share of the step.
    """

    @staticmethod
    def share_of_space_heating_step(
        *, heat_in_watt: float, share_of_full_output: float, minimum_output_in_watt: float
    ) -> float:
        """Return the fraction of a space-heating step the compressor runs, from 0 to 1.

        A step whose mean heat lies at or above the minimum output is one continuous run, even where the part-load
        ratio asks for the full output in only a part of it. Below the minimum the compressor cycles and runs the
        heat's share of the minimum. Where its full output is below its minimum, while it starts up or at a cold
        source, it runs the heat's share of that full output, the larger of the two.

        For example, with a minimum of 2000 W and a full output of 8000 W, 4000 W give 1 and 1000 W give 0.5; with a
        full output of 1500 W, 1500 W give 1.

        Args:
            heat_in_watt: The heat of the step, its mean over the step, in W.
            share_of_full_output: That heat over the most the compressor could deliver in the whole step, from 0 to 1.
            minimum_output_in_watt: The compressor's minimum thermal output, in W, 0 or more.

        Returns:
            The running share.
        """
        if share_of_full_output <= 0.0:
            return 0.0
        if minimum_output_in_watt == 0.0 or heat_in_watt >= minimum_output_in_watt:
            return 1.0
        return max(share_of_full_output, heat_in_watt / minimum_output_in_watt)

    @classmethod
    def heating_time_in_hours(
        cls,
        *,
        on_off_state: np.ndarray,
        space_heating_thermal_power_in_watt: np.ndarray,
        space_heating_ratio: np.ndarray,
        hot_water_ratio: np.ndarray,
        minimum_output_in_watt: float,
        seconds_per_timestep: int,
    ) -> float:
        """Return the time the heat pump heated in the simulated period, space heating and hot water, in h.

        A hot-water step (published state 2) counts its part-load ratio. A space-heating step (1) counts
        :meth:`share_of_space_heating_step` of its heat, with its part-load ratio as the share of the full output; at a
        ratio of 1 that is the whole step, also where only the backup rod or a defrost ran. The published heat of a
        step in which the machine starts is already reduced by the start-up, so such a step below the minimum output
        counts a little less than the compressor ran. For example, at 900 s a space-heating step at a ratio of 0.2 that
        delivers half the minimum output adds 450 s, and a hot-water step at a ratio of 0.4 adds 360 s.

        Args:
            on_off_state: The published ``OnOffStateHeatpump`` per step.
            space_heating_thermal_power_in_watt: The published ``ThermalOutputPowerSH`` per step, in W.
            space_heating_ratio: The published ``ActualPartLoadRatioSh`` per step, from 0 to 1.
            hot_water_ratio: The published ``ActualPartLoadRatioDhw`` per step, from 0 to 1.
            minimum_output_in_watt: The compressor's minimum thermal output, in W, 0 or more.
            seconds_per_timestep: The step length, in s.

        Returns:
            The heating time, in h.
        """
        space_heating = on_off_state == 1
        running_steps = float(hot_water_ratio[on_off_state == 2].sum()) + sum(
            cls.share_of_space_heating_step(
                heat_in_watt=heat_in_watt, share_of_full_output=ratio, minimum_output_in_watt=minimum_output_in_watt
            )
            for heat_in_watt, ratio in zip(
                space_heating_thermal_power_in_watt[space_heating], space_heating_ratio[space_heating], strict=True
            )
        )
        return running_steps * seconds_per_timestep / 3600


class En14825Cycling:
    """EN 14825:2022's cycling degradation coefficient for the seasonal-COP rating.

    Cdh is the standard's degradation coefficient for a machine that cycles below its minimum output: 0.9, the
    standard's default where a manufacturer has not measured it (EHPA testing regulation for air/water heat pumps
    v2.4a), for an on/off machine, and 1.0 for an inverter, which the standard treats as lossless at part load
    (:class:`CompressorControl`). HiSim applies Cdh only inside the EN 14825 rating, never to a simulated step:
    a simulation resolves its cycles explicitly and models each compressor start through :class:`StartUpProfile`.
    """

    #: hplib group 1 (air/water) is an inverter by default; every other group (2 brine/water, 3 water/water and
    #: hplib's on/off groups 4 to 6) is on/off. Owner decision of 2026-10-21 (heat-pump model rework, decision 5).
    INVERTER_HPLIB_GROUP: ClassVar[int] = 1

    #: Cdh by compressor control, dimensionless (EN 14825:2022; the EHPA testing regulation v2.4a for the 0.9).
    DEGRADATION_COEFFICIENT: ClassVar[Dict[CompressorControl, float]] = {
        CompressorControl.INVERTER: 1.0,
        CompressorControl.ON_OFF: 0.9,
    }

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
    range, so the rating uses its full output in the bin instead of any configured minimum. Cdh is 1.0 for an
    inverter, so its cycling term leaves the full-load COP unchanged. A heat pump's configuration becomes this value
    in one place, :meth:`of_config`; a test that rates a bare machine states its own.

    Args:
        compressor_control: How the compressor follows a load below its capacity.
        minimum_thermal_output_power_in_watt: The machine's lowest modulating thermal power, in W, or ``None`` for a
            machine whose rating takes its full output in the bin as its minimum.
    """

    compressor_control: CompressorControl
    minimum_thermal_output_power_in_watt: Optional[float] = None

    @property
    def cycling_degradation_coefficient(self) -> float:
        """Return Cdh of this machine's compressor control, dimensionless."""
        return En14825Cycling.DEGRADATION_COEFFICIENT[self.compressor_control]

    @classmethod
    def of_config(cls, config: "MoreAdvancedHeatPumpHPLibConfig") -> "PartLoadRating":
        """Return the cycling term of the machine a resolved heat-pump configuration describes.

        The one place a configuration becomes the rating's input, for the component's calibration and for
        RenoVisor's SCOP helper alike. For example, a configuration with ``compressor_control`` ``ON_OFF`` and a
        ``minimum_thermal_output_power_in_watt`` of 1500 gives ``PartLoadRating(ON_OFF, 1500.0)``, which the rating
        rates as an on/off unit whatever the machine's hplib group.

        Args:
            config: The heat pump's configuration, its sizable fields resolved.

        Returns:
            The machine's compressor control and minimum thermal output, in W.

        Raises:
            ConfigSizingError: If ``compressor_control`` or ``minimum_thermal_output_power_in_watt`` is unresolved.
        """
        return cls(
            compressor_control=CompressorControl(concrete(config.compressor_control)),
            minimum_thermal_output_power_in_watt=float(concrete(config.minimum_thermal_output_power_in_watt)),
        )


@dataclass(frozen=True)
class StartUpLossEnergyByMode:
    """Extra electricity of the compressor's starts by the mode of the step that draws it, in J.

    The modes are those of the heat pump's ``on_off``: 1 space heating, 2 hot water, -1 active cooling. A start-up that
    begins with hot water and goes on with space heating books each step's part in that step's mode: it is the heat of
    that mode which comes late.

    Args:
        space_heating_in_joule: The energy of space-heating start-up phases, in J.
        hot_water_in_joule: The energy of hot-water start-up phases, in J.
        cooling_in_joule: The energy of active-cooling start-up phases, in J.
    """

    space_heating_in_joule: float = 0.0
    hot_water_in_joule: float = 0.0
    cooling_in_joule: float = 0.0

    @property
    def total_in_joule(self) -> float:
        """Return the energy of all three modes, in J."""
        return self.space_heating_in_joule + self.hot_water_in_joule + self.cooling_in_joule

    def plus(self, *, mode: float, energy_in_joule: float) -> "StartUpLossEnergyByMode":
        """Return these energies with ``energy_in_joule`` added to the mode's.

        For example, ``StartUpLossEnergyByMode(hot_water_in_joule=10.0).plus(mode=2, energy_in_joule=5.0)`` has
        15 J of hot water. Adding 0 J returns the energies unchanged whatever the mode, so an off step needs no mode.

        Args:
            mode: The heat pump's mode: 1 space heating, 2 hot water, -1 active cooling.
            energy_in_joule: The energy to add, in J, 0 or more.

        Returns:
            The energies after the addition.

        Raises:
            ValueError: If the energy is negative or not a number, or the mode runs no compressor.
        """
        if not energy_in_joule >= 0.0:
            raise ValueError(f"A start-up loss energy is 0 J or more, got {energy_in_joule!r} J.")
        if energy_in_joule == 0.0:
            return self
        if mode == 1:
            return StartUpLossEnergyByMode(self.space_heating_in_joule + energy_in_joule, self.hot_water_in_joule, self.cooling_in_joule)
        if mode == 2:
            return StartUpLossEnergyByMode(self.space_heating_in_joule, self.hot_water_in_joule + energy_in_joule, self.cooling_in_joule)
        if mode == -1:
            return StartUpLossEnergyByMode(self.space_heating_in_joule, self.hot_water_in_joule, self.cooling_in_joule + energy_in_joule)
        raise ValueError(f"A compressor start enters space heating (1), hot water (2) or active cooling (-1), got {mode!r}.")


class StartUpProfile:
    """What a compressor delivers and draws while it starts: its heat rises slowly, its electricity does not.

    A run begins where the compressor starts from standstill, and where the machine turns its cycle round between
    heating and cooling, because its other heat exchanger is then the cold one. From then on two things happen at once:

    1. **The heat rises** along the first-order curve ``Q(t) = Q_steady * (1 - exp(-t / tau))``, while the refrigerant
       spreads and the condenser warms up (:meth:`thermal_ramp_share`). The heat pump books the electricity of that
       heat at the COP of the outlet the reduced heat reaches, a little better than the steady one.
    2. **The compressor draws its commanded power from the first second**, and for the first 60 s at least its hold
       power: ``P(t) = min(P_full, max(P_hold, P_commanded))``, with ``P_hold`` a share of its full load.

    The difference is the start-up loss (:meth:`start_up_loss_in_joule`), booked for the first 10 min: electricity that warms the compressor and its
    circuit instead of reaching the water. For example, an inverter with 2000 W of full load that is asked for 500 W
    draws 1000 W in its first minute; where 106.5 W of it belong to the heat, the minute loses 53.6 kJ.

    The values hold for every machine of a compressor control. They come from air-source units; no source gives others
    for a brine or water source, so those use the same.
    """

    #: The time constant ``tau`` of the heat's rise after a start, in s. Sources:
    #: - Garde, Boyer, Pignolet-Tardan, Lucas and Brau (1997), "Multiple model approach and experimental validation of
    #:   a residential air-to-air heat pump", CLIMA 2000, Liege (arXiv:1212.5665): single fitted start-up time constant
    #:   of 120 s (citing 0.32-0.47 min by Murphy and > 2 min by O'Neal).
    #: - O'Neal and Katipamula (1991, 1992), ASHRAE Transactions: single-time-constant exponential capacity rise
    #:   ``1 - exp(-t / tau)`` while compressor electrical power reaches steady state near-instantaneously.
    #: - Uhlmann and Bertsch (2012), "Theoretical and experimental investigation of startup and shutdown behavior of
    #:   residential heat pumps", International Journal of Refrigeration 35(8):2138-2149 (also cited in Baster, PhD
    #:   thesis, University of Strathclyde, 2017, section 2.3, doi:10.48730/ndz6-0r38): electrical power settles within
    #:   ~5 s and pressure differential within < 15 s while thermal output lags behind (~60 s to approach steady state
    #:   on a 16 kW air/water unit).
    #: - Qiao and Laughman (2023), Mitsubishi Electric Research Laboratories Technical Report TR2023-127 ("Theoretical
    #:   analysis of cycling losses in air source heat pump systems", International Congress of Refrigeration 2023):
    #:   off-cycle refrigerant redistribution produces heating-capacity rise times of 168-723 s (168 s with regenerative
    #:   accumulator, 723 s conventional); the 90 % rise time of a 120 s constant (``2.303 * 120 = 276 s``) lies
    #:   within that range.
    #: The 10 to 20 min an inverter's frequency ramp takes to full output is a manufacturer's compressor-protection
    #: setting, not thermal inertia, and is not modelled.
    THERMAL_TIME_CONSTANT_IN_SECONDS: ClassVar[float] = 120.0

    #: How long after a start the start-up loss is booked, in s: five time constants, 10 min, when 99.33 % of the rise
    #: is done. After it the heat closes the last 0.7 % along the same curve, and its electricity with it. The end after
    #: five time constants is a convention, not a measurement.
    START_UP_WINDOW_IN_SECONDS: ClassVar[float] = 5.0 * THERMAL_TIME_CONSTANT_IN_SECONDS

    #: The least electricity right after a start, as a share of the full load, dimensionless, by compressor control.
    #: Sources:
    #: - ``INVERTER`` (0.50): IEA HPT Annex 57 Task 3 report ("Concepts for heat pump flexibility and promising
    #:   solutions", March 2024, section 2.5.4 "Starting the heat pump compressor",
    #:   https://heatpumpingtechnologies.org/annex57/wp-content/uploads/sites/69/2024/03/task-3reportdtifinal.pdf)
    #:   documents inverter heat pumps starting at a fixed higher initial frequency (e.g. 40 Hz of typical 90-120 Hz
    #:   maximum speed) before modulating down; Panasonic inverter compressor application guidelines specify holding
    #:   50-70 rps (of ~100-120 rps maximum speed, midpoint ~50 %) for oil return after start-up, consistent with
    #:   Danfoss VZH / CDS303 inverter start-up speed guidelines (~50 rps initial speed, >= 40 rps oil-return floor).
    #:   The sources give speeds; taking the share of the speed for the share of the power is an estimate.
    #: - ``ON_OFF`` (1.0): fixed-speed compressors have no speed modulation and draw full-load electrical power within
    #:   ~5 s of start-up (Uhlmann and Bertsch 2012, Int. J. Refrig. 35(8):2138-2149; O'Neal and Katipamula 1991;
    #:   Henderson and Rengarajan 1996).
    HOLD_POWER_SHARE_OF_FULL_LOAD: ClassVar[Dict[CompressorControl, float]] = {
        CompressorControl.INVERTER: 0.50,
        CompressorControl.ON_OFF: 1.0,
    }

    #: How long the compressor holds that power after a start, in s: about 1 min in Panasonic's guidelines for inverter
    #: compressors (50-70 rps for oil return and a settled pressure), in line with the fixed-frequency start of the IEA
    #: HPT Annex 57 Task 3 report, section 2.5.4. A fixed-speed compressor has no such setting, because it runs at its
    #: full load all the time. For it the 60 s are an estimate without a source; they matter only where a step asks it for
    #: less than its full load.
    HOLD_DURATION_IN_SECONDS: ClassVar[float] = 60.0

    @classmethod
    def thermal_ramp_share(cls, *, elapsed_seconds: float, duration_in_seconds: float) -> float:
        """Return the share of its steady heat the machine delivers over a stretch of its run, from 0 to 1.

        It is the mean of ``1 - exp(-t / tau)`` from ``t0`` to ``t0 + dt``:
        ``1 - (tau / dt) * exp(-t0 / tau) * (1 - exp(-dt / tau))``
        (:meth:`~hisim.hydronics.MixedNode.relaxation_mean_factor`). For example, the first 60 s deliver 0.2131 and the
        first 900 s 0.8667, which is the mean of fifteen steps of 60 s. Why the mean: the heat of a start then does not
        depend on the step length.

        Args:
            elapsed_seconds: How long the compressor has run before, in s, 0 or more.
            duration_in_seconds: How long the stretch is, in s, 0 or more; 0 gives the share at that moment.

        Returns:
            The mean share.

        Raises:
            ValueError: If a time is negative or not a number.
        """
        if not (elapsed_seconds >= 0.0 and duration_in_seconds >= 0.0):
            raise ValueError(
                f"A compressor's run time and its next stretch are 0 s or more, got {elapsed_seconds!r} s and {duration_in_seconds!r} s."
            )
        tau_in_seconds = cls.THERMAL_TIME_CONSTANT_IN_SECONDS
        return 1.0 - math.exp(-elapsed_seconds / tau_in_seconds) * MixedNode.relaxation_mean_factor(duration_in_seconds / tau_in_seconds)

    @classmethod
    def late_heat_in_seconds(cls, *, elapsed_seconds: float, duration_in_seconds: float) -> float:
        """Return how much heat the start-up withholds over a stretch of the run, in seconds of steady heat.

        For example, a compressor that starts withholds 47.2 s of its steady heat in the first minute and 119.2 s in the
        first 10 min; over a longer run it comes close to its time constant of 120 s.

        Args:
            elapsed_seconds: How long the compressor has run before, in s, 0 or more.
            duration_in_seconds: How long the stretch is, in s, 0 or more.

        Returns:
            The withheld heat over the steady heat flow, in s, 0 or more.

        Raises:
            ValueError: If a time is negative or not a number.
        """
        return duration_in_seconds * (1.0 - cls.thermal_ramp_share(elapsed_seconds=elapsed_seconds, duration_in_seconds=duration_in_seconds))

    @classmethod
    def hold_energy_in_joule(
        cls,
        *,
        compressor_control: CompressorControl,
        elapsed_seconds: float,
        running_time_in_seconds: float,
        commanded_electrical_power_in_watt: float,
        full_load_electrical_power_in_watt: float,
    ) -> float:
        """Return what the hold power adds to the commanded power over a stretch of the run, in J.

        For example, an inverter with 2000 W of full load that is asked for 500 W adds 500 W for the 60 s of the hold,
        30 kJ, however long the stretch; asked for 1200 W, which is above the 1000 W it holds, it adds nothing.

        Args:
            compressor_control: How the compressor follows a load below its capacity.
            elapsed_seconds: How long the compressor has run before, in s, 0 or more.
            running_time_in_seconds: How long the stretch is, in s, 0 or more.
            commanded_electrical_power_in_watt: What the compressor draws while it runs, without the hold, in W.
            full_load_electrical_power_in_watt: The compressor's full load in the mode, in W.

        Returns:
            The energy, 0 or more.

        Raises:
            ValueError: If a time or a power is negative or not a number.
        """
        if not (
            elapsed_seconds >= 0.0
            and running_time_in_seconds >= 0.0
            and commanded_electrical_power_in_watt >= 0.0
            and full_load_electrical_power_in_watt >= 0.0
        ):
            raise ValueError(
                f"The hold after a start needs times and powers of 0 or more, got {elapsed_seconds=!r}, {running_time_in_seconds=!r}, "
                f"{commanded_electrical_power_in_watt=!r}, {full_load_electrical_power_in_watt=!r}."
            )
        hold_power_in_watt = cls.HOLD_POWER_SHARE_OF_FULL_LOAD[compressor_control] * full_load_electrical_power_in_watt
        held_seconds = min(elapsed_seconds + running_time_in_seconds, cls.HOLD_DURATION_IN_SECONDS) - elapsed_seconds
        return max(hold_power_in_watt - commanded_electrical_power_in_watt, 0.0) * max(held_seconds, 0.0)

    @classmethod
    def start_up_loss_in_joule(
        cls,
        *,
        compressor_control: CompressorControl,
        elapsed_seconds: float,
        running_time_in_seconds: float,
        electrical_power_in_watt: float,
        steady_electrical_power_in_watt: float,
        full_load_electrical_power_in_watt: float,
        estimated_starts: int,
        minimum_running_time_in_seconds: float,
        seconds_per_timestep: float,
    ) -> float:
        """Return the electricity of a step's start-up that does not become heat, in J.

        The compressor's commanded power is what the same step would draw with the start-up over, at most the full load.
        The loss is what the compressor draws at that power beyond the electricity of the step's heat, and what the hold
        adds (:meth:`hold_energy_in_joule`), both only up to the end of the start-up window: a step that reaches beyond it
        books the share of the withheld heat that falls within (:meth:`late_heat_in_seconds`). For example, the first
        60 s of an inverter with 2000 W of full load, asked for 500 W, whose heat takes 106.5 W, lose
        60 s * (500 - 106.5) W + 30 kJ = 53.6 kJ.

        In a long step the space-heating controller estimates starts inside the step, and the heat pump those of hot-water
        charges after such a step. Both add up fractions, so a whole start is counted once every few steps and stands for
        a whole run, beside a start the step itself begins with. Its heat is not reduced in the step: the real machine
        runs a little longer for the same heat. So each estimated start costs the loss of a whole run, which lasts its
        share of the step's running time and at least the minimum running time, also where that is longer than the
        running time in this step.

        The step's electricity and its loss stay within the full load over the whole step, not over the running time, since
        the longer run of an estimated start falls into the rest of the step. What does not fit is not booked, neither now
        nor later; that happens only where estimated starts meet a step that already runs close to its full load.

        Args:
            compressor_control: How the compressor follows a load below its capacity.
            elapsed_seconds: How long the compressor has run before the step, in s, 0 or more; 0 where it starts now.
            running_time_in_seconds: How long it runs in this step to heat or to cool, without defrosting, in s.
            electrical_power_in_watt: The electricity of the step's heat or cooling, the mean over the step, in W, 0 or more.
            steady_electrical_power_in_watt: The same with the start-up over, the mean over the step, in W, 0 or more.
            full_load_electrical_power_in_watt: The compressor's full load in the step's mode, in W, 0 or more.
            estimated_starts: The starts estimated inside the step, 0 or more.
            minimum_running_time_in_seconds: The machine's minimum running time, in s, 0 without one.
            seconds_per_timestep: The step length, in s.

        Returns:
            The loss, 0 or more; 0 in a step whose compressor does not run or only defrosts.

        Raises:
            ValueError: If an argument lies outside its range or is not a number.
        """
        if not (
            elapsed_seconds >= 0.0
            and 0.0 <= running_time_in_seconds <= seconds_per_timestep < math.inf
            and electrical_power_in_watt >= 0.0
            and steady_electrical_power_in_watt >= 0.0
            and full_load_electrical_power_in_watt >= 0.0
            and estimated_starts >= 0
            and minimum_running_time_in_seconds >= 0.0
        ):
            raise ValueError(
                f"A start-up needs times, powers and starts of 0 or more and a running time within the step, got "
                f"{elapsed_seconds=!r}, {running_time_in_seconds=!r}, {seconds_per_timestep=!r}, {electrical_power_in_watt=!r}, "
                f"{steady_electrical_power_in_watt=!r}, {full_load_electrical_power_in_watt=!r}, {estimated_starts=!r}, "
                f"{minimum_running_time_in_seconds=!r}."
            )
        if running_time_in_seconds == 0.0 or steady_electrical_power_in_watt == 0.0:
            return 0.0
        booked_in_joule = electrical_power_in_watt * seconds_per_timestep
        commanded_in_joule = min(steady_electrical_power_in_watt * seconds_per_timestep, full_load_electrical_power_in_watt * running_time_in_seconds)
        commanded_power_in_watt = commanded_in_joule / running_time_in_seconds
        loss_in_joule = 0.0
        window_in_seconds = min(running_time_in_seconds, cls.START_UP_WINDOW_IN_SECONDS - elapsed_seconds)
        if window_in_seconds > 0.0:
            share_within_window = cls.late_heat_in_seconds(elapsed_seconds=elapsed_seconds, duration_in_seconds=window_in_seconds) / (
                cls.late_heat_in_seconds(elapsed_seconds=elapsed_seconds, duration_in_seconds=running_time_in_seconds)
            )
            loss_in_joule = share_within_window * max(commanded_in_joule - booked_in_joule, 0.0) + cls.hold_energy_in_joule(
                compressor_control=compressor_control,
                elapsed_seconds=elapsed_seconds,
                running_time_in_seconds=running_time_in_seconds,
                commanded_electrical_power_in_watt=commanded_power_in_watt,
                full_load_electrical_power_in_watt=full_load_electrical_power_in_watt,
            )
        if estimated_starts > 0:
            run_in_seconds = max(running_time_in_seconds / estimated_starts, minimum_running_time_in_seconds)
            late_heat_in_seconds = cls.late_heat_in_seconds(
                elapsed_seconds=0.0, duration_in_seconds=min(run_in_seconds, cls.START_UP_WINDOW_IN_SECONDS)
            )
            loss_in_joule += estimated_starts * (
                commanded_power_in_watt * late_heat_in_seconds
                + cls.hold_energy_in_joule(
                    compressor_control=compressor_control,
                    elapsed_seconds=0.0,
                    running_time_in_seconds=run_in_seconds,
                    commanded_electrical_power_in_watt=commanded_power_in_watt,
                    full_load_electrical_power_in_watt=full_load_electrical_power_in_watt,
                )
            )
        return min(loss_in_joule, max(full_load_electrical_power_in_watt * seconds_per_timestep - booked_in_joule, 0.0))
