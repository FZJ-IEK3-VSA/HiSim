"""The compressor's control type, EN 14825's cycling term of a rating and the loss of one start.

:class:`CompressorControl` says how a compressor follows a load below its capacity, and :class:`CompressorRunningTime`
how long it runs in a step. :class:`PartLoadRating`
carries that choice into :class:`~.seasonal_cop.StandardizedSeasonalCop`, whose bins lose efficiency to cycling
wherever the demand lies below the machine's minimum output. :class:`En14825Cycling` holds the standard's
degradation coefficient, the cycling test HiSim assumes for it and the start-up loss that test's whole deficit
implies, which the heat pump component books for every compressor start. :class:`StartUpLossLedger` books that
energy without ever raising the compressor's electricity above its full load, carrying what does not fit into the
next running steps, and keeps every joule under the mode of the start that created it, so the heat pump adds it to
that mode's electricity.
"""

import math
from dataclasses import dataclass, field
from enum import Enum, unique
from typing import TYPE_CHECKING, ClassVar, Dict, Optional, Tuple

import numpy as np

from hisim.config import concrete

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
    """How long the compressor runs: the one rule for the brine pump, the defrost and the heating-time KPI.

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
        ratio of 1 that is the whole step, also where only the backup rod or a defrost ran. For example, at 900 s a
        space-heating step at a ratio of 0.2 that delivers half the minimum output adds 450 s, and a hot-water step at
        a ratio of 0.4 adds 360 s.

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
    """EN 14825:2022's cycling degradation coefficient and the start-up loss one of its test cycles implies.

    Cdh is the standard's degradation coefficient for a machine that cycles below its minimum output: 0.9, the
    standard's default where a manufacturer has not measured it (EHPA testing regulation for air/water heat pumps
    v2.4a), for an on/off machine, and 1.0 for an inverter, which the standard treats as lossless at part load
    (:class:`CompressorControl`). HiSim applies Cdh only inside the EN 14825 rating, never to a simulated step:
    a simulation resolves its cycles explicitly and charges :attr:`START_UP_LOSS_TIME_IN_SECONDS` of the step's
    full-load electricity per compressor start instead, booked without ever raising the compressor's electricity above
    its full load (:class:`StartUpLossLedger`).

    The loss is booked for every compressor control, the inverter included, although the inverter's Cdh of 1.0
    would make the derivation below give 0 s. The two answer different questions (rework decision 5): the rating
    answers the label, and an inverter's datasheet SCOP is measured where it modulates, so its rating points hardly
    cycle; the simulated starts answer the run, and every start HiSim simulates is a real pressure build-up of a
    cold machine, whatever its compressor control.
    """

    #: hplib group 1 (air/water) is an inverter by default; every other group (2 brine/water, 3 water/water and
    #: hplib's on/off groups 4 to 6) is on/off. Owner decision of 2026-10-21 (heat-pump model rework, decision 5).
    INVERTER_HPLIB_GROUP: ClassVar[int] = 1

    #: Cdh by compressor control, dimensionless (EN 14825:2022; the EHPA testing regulation v2.4a for the 0.9).
    DEGRADATION_COEFFICIENT: ClassVar[Dict[CompressorControl, float]] = {
        CompressorControl.INVERTER: 1.0,
        CompressorControl.ON_OFF: 0.9,
    }

    #: On-time of the Cdh cycling test the derivation assumes, in s: 10 min on and 10 min off, so the test's
    #: part-load ratio is 0.5. Provisional: this cycle is HiSim's assumption, not a cited clause of EN 14825:2022,
    #: whose cycling-test text is not in the repository (bead hisim-compressor-warm-up-source-8c3e).
    CDH_TEST_CYCLE_ON_TIME_IN_SECONDS: ClassVar[float] = 600.0

    #: Part-load ratio of that test cycle (on-time over cycle time), dimensionless. Provisional, as the on-time.
    CDH_TEST_PART_LOAD_RATIO: ClassVar[float] = 0.5

    #: The start-up loss of one compressor start as an equivalent time of full-load electricity, in s: 60 s.
    #:
    #: Derivation from the whole deficit of the Cdh test cycle (owner decision of 2026-11-07, rework decision 15).
    #: The test runs t_on = 600 s on and t_off = 600 s off, so CR = t_on / (t_on + t_off) = 0.5, one start per
    #: 1,200 s cycle. A machine that draws its full-load electrical power P_el for t_on + t_start_loss but only
    #: delivers heat for t_on has a cyclic COP of COP_full * t_on / (t_on + t_start_loss), where P_el is the draw
    #: that goes with COP_full. The rating's own term at that CR is COP_full * CR / (Cdh * CR + 1 - Cdh). Equating
    #: the two and solving for the loss gives
    #:
    #:     t_start_loss = t_on * (1 - Cdh) * (1 - CR) / CR
    #:                 = 600 s * (1 - 0.9) * (1 - 0.5) / 0.5 = 60 s.
    #:
    #: Nothing is subtracted for the simulation's separate start-up ramp: the ramp delays heat at a proportionally
    #: lower electricity draw and so changes neither the electricity per kWh of heat nor a run's total, while this
    #: term is electricity that never becomes heat. Both stay (heat-pump modulation spec, section 4.6).
    #:
    #: Provisional (owner decision of 2026-12-13): the 60 s rest on the assumed test cycle above, and they lie inside
    #: the 1-2 min of full electrical power per start the rework spec's Q7 gives as the order of magnitude. A
    #: sourced warm-up time per start replaces them (bead hisim-compressor-warm-up-source-8c3e).
    #:
    #: The energy is what a start owes, not what its first step draws: a step books it only up to the compressor's
    #: full load in its mode, so a start never draws more than full load (owner decision of 2026-12-14,
    #: :class:`StartUpLossLedger`; bead hisim-start-up-power-profile-1b4b models the start phase itself).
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
    """Start-up loss energies by the mode of the compressor start they belong to, in J.

    The ledger of a heat pump's start-up loss keeps what its starts created, booked and dropped this way, and a step's
    booked energy by mode is what the heat pump adds to each mode's electricity. The modes are those of the heat
    pump's ``on_off``: 1 space heating, 2 hot water, -1 active cooling.

    Args:
        space_heating_in_joule: The energy of the space-heating starts, in J.
        hot_water_in_joule: The energy of the hot-water starts, in J.
        cooling_in_joule: The energy of the active-cooling starts, in J.
    """

    space_heating_in_joule: float = 0.0
    hot_water_in_joule: float = 0.0
    cooling_in_joule: float = 0.0

    @property
    def total_in_joule(self) -> float:
        """Return the energy of all three modes, in J."""
        return self.space_heating_in_joule + self.hot_water_in_joule + self.cooling_in_joule

    def combined_with(self, other: "StartUpLossEnergyByMode") -> "StartUpLossEnergyByMode":
        """Return these energies and ``other`` added mode by mode, in J.

        For example, 10 J of space heating combined with 5 J of space heating and 3 J of hot water give 15 J of space
        heating and 3 J of hot water. The ledger adds a step's booked or dropped energies to the run's this way.

        Args:
            other: The energies to add, by mode, in J.

        Returns:
            The sums by mode.
        """
        return StartUpLossEnergyByMode(
            self.space_heating_in_joule + other.space_heating_in_joule,
            self.hot_water_in_joule + other.hot_water_in_joule,
            self.cooling_in_joule + other.cooling_in_joule,
        )

    def plus(self, *, mode: float, energy_in_joule: float) -> "StartUpLossEnergyByMode":
        """Return these energies with ``energy_in_joule`` added to the mode's.

        For example, ``StartUpLossEnergyByMode(hot_water_in_joule=10.0).plus(mode=2, energy_in_joule=5.0)`` has
        15 J of hot water. Adding 0 J returns the energies unchanged whatever the mode, so an off step that drops
        nothing needs no mode.

        Args:
            mode: The heat pump's mode of the start: 1 space heating, 2 hot water, -1 active cooling.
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


@dataclass(frozen=True)
class StartUpLossLedger:
    """The start-up loss energy a heat pump's compressor starts created, still owe, booked and dropped, in J.

    Every start creates :attr:`En14825Cycling.START_UP_LOSS_TIME_IN_SECONDS` of the compressor's full-load electricity
    in the mode it enters. A step books that energy only where the compressor runs and only up to its full load: the
    compressor's running draw plus the loss never exceeds the step's full-load electricity of the mode it runs in
    (:meth:`booked_power_in_watt`). What does not fit stays pending into the next steps the compressor runs in, and a
    new start adds its own energy behind it. A step whose compressor does not run (off, a space-heating step at ratio
    0, passive cooling) books nothing and drops what is pending. Owner decision of 2026-12-14: an inverter's start
    draws at least its start/hold power and at most full load, never more (heat-pump model rework spec, Q7).

    Every joule keeps the mode of the start that created it, and the heat pump adds what a step books to that mode's
    electricity (owner decision of 2026-12-14, bead hisim-start-up-loss-spf-5e4b). The pending energy is a queue,
    oldest start first: a step books from the front, so energy a hot-water start left pending and a later step books
    while the compressor runs space heating still counts as hot-water electricity. A stop drops each pending part
    under its own start's mode.

    The ledger is part of the heat pump's step state, so every pass of a step starts from the ledger the step started
    with and only the converged pass advances it. It is immutable, and :meth:`after_step` returns the next one.

    Args:
        pending: The energy created and not yet booked, as (mode of its start, energy in J) pairs, oldest first; the
            modes are 1 space heating, 2 hot water, -1 active cooling.
        created: The energy the starts created over the run so far, by the mode of the start, in J.
        booked: The energy booked over the run so far, by the mode of the start, in J.
        dropped: The energy dropped at stops over the run so far, by the mode of the start, in J.
    """

    pending: Tuple[Tuple[float, float], ...] = ()
    created: StartUpLossEnergyByMode = field(default_factory=StartUpLossEnergyByMode)
    booked: StartUpLossEnergyByMode = field(default_factory=StartUpLossEnergyByMode)
    dropped: StartUpLossEnergyByMode = field(default_factory=StartUpLossEnergyByMode)

    #: Joules per kilowatt-hour, for :meth:`summary`.
    JOULES_PER_KILOWATT_HOUR: ClassVar[float] = 3.6e6

    @property
    def pending_energy_in_joule(self) -> float:
        """Return the energy created and not yet booked, of every mode, in J."""
        return sum(energy_in_joule for _mode, energy_in_joule in self.pending)

    @staticmethod
    def booked_power_in_watt(
        *,
        pending_energy_in_joule: float,
        full_load_electrical_power_in_watt: float,
        compressor_electrical_power_in_watt: float,
        seconds_per_timestep: float,
    ) -> float:
        """Return the mean start-up loss power a step whose compressor runs books, in W.

        The step books the whole pending energy as a mean power over its length, at most the headroom between the
        compressor's running draw and its full load in the step's mode, and never less than 0. For example, a 60 s
        step that owes 60 s of a 2,000 W full load (120 kJ) while its compressor draws 800 W books
        ``min(120,000 J / 60 s, 2,000 W - 800 W) = 1,200 W``; the remaining 48 kJ stay pending. At 900 s the
        bound is the step-average one: a compressor that runs half of the step at that full load draws 1,000 W on
        average and books ``min(120,000 J / 900 s, 1,000 W) = 133.3 W``.

        Args:
            pending_energy_in_joule: The energy owed at this step, the step's own starts included, in J, 0 or more.
            full_load_electrical_power_in_watt: The compressor's full-load electricity in the step's mode, in W.
            compressor_electrical_power_in_watt: The compressor's mean running electricity in the step, in W.
            seconds_per_timestep: The step length, in s.

        Returns:
            The booked mean power, in W, between 0 and the headroom.

        Raises:
            ValueError: If the pending energy or a power is negative or not a number, or the step is not positive.
        """
        if not pending_energy_in_joule >= 0.0:
            raise ValueError(f"A pending start-up loss is 0 J or more, got {pending_energy_in_joule!r} J.")
        if not full_load_electrical_power_in_watt >= 0.0:
            raise ValueError(
                f"A compressor's full-load electricity is 0 W or more, got {full_load_electrical_power_in_watt!r} W."
            )
        if not compressor_electrical_power_in_watt >= 0.0:
            raise ValueError(
                f"A compressor's running electricity is 0 W or more, got {compressor_electrical_power_in_watt!r} W."
            )
        if not seconds_per_timestep > 0:
            raise ValueError(f"A step lasts more than 0 s, got {seconds_per_timestep!r} s.")
        headroom_in_watt = max(full_load_electrical_power_in_watt - compressor_electrical_power_in_watt, 0.0)
        return min(pending_energy_in_joule / seconds_per_timestep, headroom_in_watt)

    @staticmethod
    def taken_oldest_first(
        pending: Tuple[Tuple[float, float], ...], energy_in_joule: float
    ) -> Tuple[StartUpLossEnergyByMode, Tuple[Tuple[float, float], ...]]:
        """Return the energy taken from the front of a pending queue, by mode, and the queue left behind.

        The oldest start's energy goes first; a part only partly taken stays at the front with its remainder. For
        example, taking 150 J from ``((2, 100.0), (1, 80.0))`` takes 100 J of hot water and 50 J of space heating and
        leaves ``((1, 30.0),)``. Taking more than the queue holds takes all of it.

        Args:
            pending: (mode of the start, energy in J) pairs, oldest first.
            energy_in_joule: The energy to take, in J, 0 or more.

        Returns:
            The energy taken by the mode of its start, in J, and the remaining queue.

        Raises:
            ValueError: If the energy to take is negative or not a number.
        """
        if not energy_in_joule >= 0.0:
            raise ValueError(f"A booked start-up loss is 0 J or more, got {energy_in_joule!r} J.")
        taken = StartUpLossEnergyByMode()
        remaining = list(pending)
        left_to_take_in_joule = energy_in_joule
        while remaining and left_to_take_in_joule > 0.0:
            mode, part_in_joule = remaining[0]
            share_in_joule = min(part_in_joule, left_to_take_in_joule)
            taken = taken.plus(mode=mode, energy_in_joule=share_in_joule)
            left_to_take_in_joule -= share_in_joule
            if share_in_joule < part_in_joule:
                remaining[0] = (mode, part_in_joule - share_in_joule)
            else:
                remaining.pop(0)
        return taken, tuple(remaining)

    def after_step(
        self,
        *,
        mode: float,
        created_energy_in_joule: float,
        full_load_electrical_power_in_watt: float,
        compressor_electrical_power_in_watt: float,
        seconds_per_timestep: float,
    ) -> Tuple[StartUpLossEnergyByMode, "StartUpLossLedger"]:
        """Return the energy the step books, by the mode of the start it came from, in J, and the ledger after the step.

        A step whose compressor draws electricity queues its own starts' energy behind what is pending and books what
        fits under its full load (:meth:`booked_power_in_watt`), oldest start first (:meth:`taken_oldest_first`); the
        rest stays pending. A step whose compressor draws none books nothing and drops the whole queue, each part under
        its own start's mode. For example, a hot-water start at 60 s whose compressor already draws its full load
        books nothing and keeps 120 kJ of hot water pending; a later space-heating step with 1,000 W of headroom books
        60 kJ of it, still hot water, and an off step drops the rest as hot water.

        Args:
            mode: The heat pump's published mode in the step: 1 space heating, 2 hot water, -1 cooling, 0 off.
            created_energy_in_joule: The energy of the step's own compressor starts, in J, 0 or more; 0 in a step
                whose compressor draws no electricity.
            full_load_electrical_power_in_watt: The compressor's full-load electricity in the step's mode, in W; any
                value of 0 or more where nothing is owed.
            compressor_electrical_power_in_watt: The compressor's mean running electricity in the step, in W.
            seconds_per_timestep: The step length, in s.

        Returns:
            The energy booked in the step by mode, in J, and the ledger after the step.

        Raises:
            ValueError: If a step whose compressor draws nothing creates energy, or an argument is out of range
                (:meth:`booked_power_in_watt`, :meth:`StartUpLossEnergyByMode.plus`).
        """
        created = self.created.plus(mode=mode, energy_in_joule=created_energy_in_joule)
        pending = self.pending
        if created_energy_in_joule > 0.0:
            if pending and pending[-1][0] == mode:
                pending = pending[:-1] + ((mode, pending[-1][1] + created_energy_in_joule),)
            else:
                pending = pending + ((mode, created_energy_in_joule),)
        if not compressor_electrical_power_in_watt > 0.0:
            if created_energy_in_joule > 0.0:
                raise ValueError(
                    f"A step whose compressor draws no electricity starts no compressor, got {created_energy_in_joule!r} J "
                    "of start-up loss for it."
                )
            dropped, _nothing_left = self.taken_oldest_first(pending, math.inf)
            return StartUpLossEnergyByMode(), StartUpLossLedger(
                pending=(),
                created=created,
                booked=self.booked,
                dropped=self.dropped.combined_with(dropped),
            )
        booked_power_in_watt = self.booked_power_in_watt(
            pending_energy_in_joule=sum(energy_in_joule for _mode, energy_in_joule in pending),
            full_load_electrical_power_in_watt=full_load_electrical_power_in_watt,
            compressor_electrical_power_in_watt=compressor_electrical_power_in_watt,
            seconds_per_timestep=seconds_per_timestep,
        )
        booked_in_step, pending = self.taken_oldest_first(pending, booked_power_in_watt * seconds_per_timestep)
        return booked_in_step, StartUpLossLedger(
            pending=pending,
            created=created,
            booked=self.booked.combined_with(booked_in_step),
            dropped=self.dropped,
        )

    def summary(self) -> str:
        """Return one line of what the starts owed, booked, dropped and still owe over the run, by mode, in kWh.

        The heat pump logs it after the run. Every energy is split by the mode of the start it came from, and the
        dropped share is of the created energy. For example, 10 kWh created by hot-water starts, 9 booked and 1
        dropped read "start-up loss created 10.000 kWh (space heating 0.000, hot water 10.000, cooling 0.000 kWh),
        booked 9.000 kWh (space heating 0.000, hot water 9.000, cooling 0.000 kWh), dropped 1.000 kWh (10.0 % of
        created; space heating 0.000, hot water 1.000, cooling 0.000 kWh), pending at the end 0.000 kWh".

        Returns:
            The summary line.
        """
        per_kilowatt_hour = 1.0 / self.JOULES_PER_KILOWATT_HOUR

        def by_mode(energies: StartUpLossEnergyByMode) -> str:
            """Return the three modes' energies in kWh."""
            return (
                f"space heating {energies.space_heating_in_joule * per_kilowatt_hour:.3f}, "
                f"hot water {energies.hot_water_in_joule * per_kilowatt_hour:.3f}, "
                f"cooling {energies.cooling_in_joule * per_kilowatt_hour:.3f} kWh"
            )

        created, booked, dropped = self.created, self.booked, self.dropped
        dropped_share_in_percent = 100.0 * dropped.total_in_joule / created.total_in_joule if created.total_in_joule > 0.0 else 0.0
        return (
            f"start-up loss created {created.total_in_joule * per_kilowatt_hour:.3f} kWh ({by_mode(created)}), "
            f"booked {booked.total_in_joule * per_kilowatt_hour:.3f} kWh ({by_mode(booked)}), "
            f"dropped {dropped.total_in_joule * per_kilowatt_hour:.3f} kWh ({dropped_share_in_percent:.1f} % of created; "
            f"{by_mode(dropped)}), "
            f"pending at the end {self.pending_energy_in_joule * per_kilowatt_hour:.3f} kWh"
        )


@dataclass(frozen=True)
class HotWaterSwitchOverTracker:
    """Coarse-step compressor-start tracker for hot-water charges beginning after a cycling space-heating step.

    Above the part-load threshold (> 600 s), a space-heating step whose delivered mean power lies below the
    compressor's minimum output cycles at the minimum output with running share ``tau = P_delivered / P_min`` and
    idle share ``1 - tau``. When a hot-water charge begins straight after such a step (published mode ``1 -> 2``,
    excluding a ``2 -> 1 -> 2`` priority-limit pause inside an ongoing charge), the coarse single-mode step sees a
    ``1 -> 2`` switch and counts no compressor start, whereas a fine-step run starts the compressor whenever it is
    in its idle phase (probability ``1 - tau``).

    This immutable state carries the preceding step's cycling idle share and a fractional start accumulator across
    steps, emitting whole starts when the accumulator crosses 1 (using the same rounding tolerance as the
    space-heating hysteresis-cycle estimator). At and below the part-load threshold :meth:`after_step` returns 0
    starts and ``self`` unchanged, leaving fine-step runs bit-identical.
    """

    #: Rounding tolerance matching :attr:`MoreAdvancedHeatPumpHPLibControllerSpaceHeating.START_COUNT_ROUNDING_TOLERANCE`.
    ROUNDING_TOLERANCE: ClassVar[float] = 1e-9

    #: Idle share ``1 - tau`` of the preceding step if it was a cycling space-heating step not preceded by hot water,
    #: else 0.0.
    preceding_cycling_idle_share: float = 0.0
    #: Fractional hot-water switch-over starts carried to the next step, in ``[0, 1)``.
    accumulated_starts: float = 0.0

    def after_step(
        self,
        *,
        runs_part_load: bool,
        previous_published_mode: float,
        published_mode: float,
        space_heating_actual_ratio: float,
        hot_water_actual_ratio: float,
        space_heating_thermal_power_in_watt: float,
        minimum_thermal_power_in_watt: float,
    ) -> Tuple[int, "HotWaterSwitchOverTracker"]:
        """Return whole switch-over starts emitted in this step and the tracker state for the next step.

        Args:
            runs_part_load: Whether the simulation step length exceeds the part-load threshold (> 600 s).
            previous_published_mode: Published mode of the preceding step (1 SH, 2 DHW, -1 cooling, 0 off).
            published_mode: Published mode of this step.
            space_heating_actual_ratio: Actual space-heating part-load ratio of this step, in ``[0, 1]``.
            hot_water_actual_ratio: Actual hot-water part-load ratio of this step, in ``[0, 1]``.
            space_heating_thermal_power_in_watt: Delivered space-heating thermal power of this step, in W.
            minimum_thermal_power_in_watt: Compressor minimum thermal output power, in W, 0 or more.

        Returns:
            Tuple ``(whole_starts, next_tracker)`` where ``whole_starts`` is 0 or more.

        Raises:
            ValueError: If ``minimum_thermal_power_in_watt`` is negative.
        """
        if minimum_thermal_power_in_watt < 0.0:
            raise ValueError(
                f"A compressor's minimum thermal output is 0 W or more, got {minimum_thermal_power_in_watt!r} W."
            )
        if not runs_part_load:
            return 0, self
        whole_starts = 0
        remainder = self.accumulated_starts
        if (
            previous_published_mode == 1
            and published_mode == 2
            and hot_water_actual_ratio > 0.0
            and self.preceding_cycling_idle_share > 0.0
        ):
            total = remainder + self.preceding_cycling_idle_share
            whole_starts = math.floor(total + self.ROUNDING_TOLERANCE)
            remainder = max(total - whole_starts, 0.0)
        next_idle_share = 0.0
        if (
            published_mode == 1
            and previous_published_mode != 2
            and 0.0 < space_heating_actual_ratio < 1.0
            and 0.0 < space_heating_thermal_power_in_watt < minimum_thermal_power_in_watt
        ):
            next_idle_share = 1.0 - space_heating_thermal_power_in_watt / minimum_thermal_power_in_watt
        return whole_starts, HotWaterSwitchOverTracker(
            preceding_cycling_idle_share=next_idle_share,
            accumulated_starts=remainder,
        )
