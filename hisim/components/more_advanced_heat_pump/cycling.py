"""The compressor's control type, EN 14825's cycling term of a rating and the physical start-up phase.

:class:`CompressorControl` says how a compressor follows a load below its capacity. :class:`PartLoadRating`
carries that choice into :class:`~.seasonal_cop.StandardizedSeasonalCop`, whose bins lose efficiency to cycling
wherever the demand lies below the machine's minimum output. :class:`En14825Cycling` holds the standard's
degradation coefficient for the EN 14825 rating. :class:`StartUpProfile` holds the sourced physical start-up hold
power, hold duration and thermal-ramp time constant per compressor control, and :class:`StartUpPhaseState` tracks a
running compressor's elapsed start-up time across steps (and integrates coarse-step starts analytically) so that
every start draws at least its hold power and at most its full load while delivering ramped heat, with zero carry-over
across stops.
"""

import math
from dataclasses import dataclass, field
from enum import Enum, unique
from typing import TYPE_CHECKING, ClassVar, Dict, Optional, Tuple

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


class En14825Cycling:
    """EN 14825:2022's cycling degradation coefficient for the seasonal-COP rating.

    Cdh is the standard's degradation coefficient for a machine that cycles below its minimum output: 0.9, the
    standard's default where a manufacturer has not measured it (EHPA testing regulation for air/water heat pumps
    v2.4a), for an on/off machine, and 1.0 for an inverter, which the standard treats as lossless at part load
    (:class:`CompressorControl`). HiSim applies Cdh only inside the EN 14825 rating, never to a simulated step:
    a simulation resolves its cycles explicitly and models each compressor start through :class:`StartUpProfile` and
    :class:`StartUpPhaseState`.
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
    """Start-up excess electrical energies by the mode of the step they belong to, in J.

    The modes are those of the heat pump's ``on_off``: 1 space heating, 2 hot water, -1 active cooling.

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

    def combined_with(self, other: "StartUpLossEnergyByMode") -> "StartUpLossEnergyByMode":
        """Return these energies and ``other`` added mode by mode, in J.

        For example, 10 J of space heating combined with 5 J of space heating and 3 J of hot water give 15 J of space
        heating and 3 J of hot water.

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
    """Sourced physical start-up power profile and thermal-ramp laws of a heat-pump compressor.

    After a compressor starts from standstill, two transient phenomena occur simultaneously:

    1. **Electrical start-up hold phase**: for ``t < t_hold`` after start, the compressor draws
       ``P_el(t) = min(P_full, max(P_hold, P_cmd))`` — at least its fixed start/oil-return hold power
       ``P_hold = f_hold * P_full``, at least the controller's steady-state target draw ``P_cmd``, and never more
       than the mode's full-load electrical power ``P_full``. After ``t_hold`` it draws ``P_cmd``.
    2. **Thermal-output rise**: while refrigerant redistributes and the condenser warms up, delivered heat rises
       along the first-order curve ``Q(t) = Q_cmd * (1 - exp(-t / tau_th))``, whose steady-state electricity
       equivalent is ``P_cmd * (1 - exp(-t / tau_th))``.

    The difference ``P_excess(t) = P_el(t) - P_cmd * (1 - exp(-t / tau_th))`` is the start-up excess electricity that
    warms the compressor and refrigerant circuit instead of reaching the water loop:

    - It never exceeds ``P_full - P_el_steady`` (so total compressor draw never exceeds full load in any step).
    - Integrating ``P_excess(t)`` over a single step ``[t0, t0 + dt]`` at 60 s telescopes analytically to the exact
      same integral over a coarse step (900 s or 3600 s).
    - Stopping the compressor ends the start-up phase immediately with zero carry-over and zero dropped remainder.
    """

    #: First-order thermal-output time constant during compressor start-up, in s: delivered thermal power follows
    #: ``1 - exp(-t / tau_th)``. Sources:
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
    #:   accumulator, 723 s conventional); the 90 % rise time of ``tau_th = 120 s`` (``2.303 * 120 = 276 s``) lies
    #:   within that range. Owner decision of 2026-11-26 for the 120 s constant.
    THERMAL_TIME_CONSTANT_IN_SECONDS: ClassVar[float] = 120.0

    #: Duration of the active start-up transient window, in s: ``5 * tau_th = 600 s`` (10 min), at which
    #: ``1 - exp(-5) = 99.33 %`` of the thermal transient is complete and matching the default 600 s minimum run time.
    #: Bounding the window avoids a tiny asymptotic exponential tail after steady-state operation is reached.
    START_UP_WINDOW_IN_SECONDS: ClassVar[float] = 5.0 * THERMAL_TIME_CONSTANT_IN_SECONDS

    #: Minimum electrical power share of full load held during the initial start-up / oil-return phase, dimensionless,
    #: by compressor control. Sources:
    #: - ``INVERTER`` (0.50): IEA HPT Annex 57 Task 3 report ("Concepts for heat pump flexibility and promising
    #:   solutions", March 2024, section 2.5.4 "Starting the heat pump compressor",
    #:   https://heatpumpingtechnologies.org/annex57/wp-content/uploads/sites/69/2024/03/task-3reportdtifinal.pdf)
    #:   documents inverter heat pumps starting at a fixed higher initial frequency (e.g. 40 Hz of typical 90-120 Hz
    #:   maximum speed) before modulating down; Panasonic inverter compressor application guidelines specify holding
    #:   50-70 rps (of ~100-120 rps maximum speed, midpoint ~50 %) for oil return after start-up, consistent with
    #:   Danfoss VZH / CDS303 inverter start-up speed guidelines (~50 rps initial speed, >= 40 rps oil-return floor).
    #: - ``ON_OFF`` (1.0): fixed-speed compressors have no speed modulation and draw full-load electrical power within
    #:   ~5 s of start-up (Uhlmann and Bertsch 2012, Int. J. Refrig. 35(8):2138-2149; O'Neal and Katipamula 1991;
    #:   Henderson and Rengarajan 1996).
    HOLD_POWER_SHARE_OF_FULL_LOAD: ClassVar[Dict[CompressorControl, float]] = {
        CompressorControl.INVERTER: 0.50,
        CompressorControl.ON_OFF: 1.0,
    }

    #: Duration of the fixed start-up / oil-return hold phase after compressor start, in s, by compressor control.
    #: Sources:
    #: - ``INVERTER`` (60.0 s): Panasonic inverter compressor technical/application guidelines specify holding
    #:   50-70 rps for about 1 min (60 s) after start-up for oil return and pressure stabilization (consistent with the
    #:   initial fixed-frequency start-up phase of IEA HPT Annex 57 Task 3 report section 2.5.4, March 2024).
    #: - ``ON_OFF`` (60.0 s): fixed-speed compressors already run at 100 % full load throughout the run (Uhlmann and
    #:   Bertsch 2012 report ~60 s for thermal output to approach steady state while electrical draw stays at full load).
    HOLD_DURATION_IN_SECONDS: ClassVar[Dict[CompressorControl, float]] = {
        CompressorControl.INVERTER: 60.0,
        CompressorControl.ON_OFF: 60.0,
    }

    @classmethod
    def thermal_ramp_share(cls, *, elapsed_seconds: float, duration_in_seconds: float) -> float:
        """Return the exact step-mean share of steady-state thermal output over ``[elapsed, elapsed + duration]``.

        Evaluates ``(1 / dt) * integral_{t0}^{t0 + dt} (1 - exp(-t / tau_th)) dt``
        ``= 1 - (tau_th / dt) * exp(-t0 / tau_th) * (1 - exp(-dt / tau_th))``.
        For example, over ``[0, 60 s]`` with ``tau_th = 120 s`` this returns ``0.21306``; over ``[0, 900 s]``
        it returns ``0.86674``, equal to the mean of fifteen consecutive 60 s steps.

        Args:
            elapsed_seconds: Compressor run time before this step, in s, 0 or more.
            duration_in_seconds: Step length, in s, above 0.

        Returns:
            The mean thermal delivery share in ``(0, 1]``.

        Raises:
            ValueError: If ``elapsed_seconds`` is negative/non-finite or ``duration_in_seconds`` is not positive.
        """
        if not (math.isfinite(elapsed_seconds) and elapsed_seconds >= 0.0):
            raise ValueError(f"Elapsed start-up time must be a finite duration of 0 s or more, got {elapsed_seconds!r} s.")
        if not (math.isfinite(duration_in_seconds) and duration_in_seconds > 0.0):
            raise ValueError(f"Step duration must be a finite duration above 0 s, got {duration_in_seconds!r} s.")
        tau = cls.THERMAL_TIME_CONSTANT_IN_SECONDS
        return 1.0 - (tau / duration_in_seconds) * math.exp(-elapsed_seconds / tau) * (
            1.0 - math.exp(-duration_in_seconds / tau)
        )

    @classmethod
    def step_thermal_ramp_share(
        cls,
        *,
        mode: float,
        passive_cooling: bool,
        time_on_heating_in_seconds: float,
        cooling_started_up_share: float,
        seconds_per_timestep: float,
    ) -> float:
        """Return the thermal-ramp share applied by the heat pump in ``mode`` for one step."""
        if mode in (1, 2):
            return cls.thermal_ramp_share(
                elapsed_seconds=time_on_heating_in_seconds, duration_in_seconds=seconds_per_timestep
            )
        if mode == -1 and not passive_cooling:
            return cooling_started_up_share
        return 1.0

    @classmethod
    def cooling_ramp_share(
        cls,
        *,
        on_off: float,
        passive_cooling: bool,
        published_previous_mode: float,
        start_up_phase: "StartUpPhaseState",
        seconds_per_timestep: float,
    ) -> float:
        """Return the thermal-ramp share for active cooling (ramped on a cold start from off, else 1.0)."""
        if on_off == -1 and not passive_cooling and (published_previous_mode == 0 or start_up_phase.active):
            elapsed = 0.0 if published_previous_mode == 0 else start_up_phase.elapsed_seconds
            return cls.thermal_ramp_share(elapsed_seconds=elapsed, duration_in_seconds=seconds_per_timestep)
        return 1.0

    @staticmethod
    def hold_overlap_seconds(
        *, elapsed_seconds: float, duration_in_seconds: float, hold_duration_in_seconds: float
    ) -> float:
        """Return the overlap of ``[elapsed_seconds, elapsed_seconds + duration_in_seconds]`` with ``[0, hold_duration]``, in s."""
        if not (math.isfinite(elapsed_seconds) and elapsed_seconds >= 0.0):
            raise ValueError(f"Elapsed start-up time must be 0 s or more, got {elapsed_seconds!r} s.")
        if not (math.isfinite(duration_in_seconds) and duration_in_seconds > 0.0):
            raise ValueError(f"Duration must be above 0 s, got {duration_in_seconds!r} s.")
        if not (math.isfinite(hold_duration_in_seconds) and hold_duration_in_seconds >= 0.0):
            raise ValueError(f"Hold duration must be 0 s or more, got {hold_duration_in_seconds!r} s.")
        return max(0.0, min(elapsed_seconds + duration_in_seconds, hold_duration_in_seconds) - elapsed_seconds)

    @classmethod
    def interval_excess_energy_in_joule(
        cls,
        *,
        compressor_control: CompressorControl,
        elapsed_seconds: float,
        run_duration_in_seconds: float,
        commanded_electrical_power_in_watt: float,
        full_load_electrical_power_in_watt: float,
    ) -> float:
        """Return the analytical start-up excess electrical energy over ``[elapsed, elapsed + run_duration]``, in J.

        Integrates ``P_el(t) - P_cmd * (1 - exp(-t / tau_th))`` over the portion of ``[t0, t0 + T_run]`` that lies
        inside ``[0, START_UP_WINDOW_IN_SECONDS]``:

        - Hold-frequency boost: ``max(P_hold - P_cmd, 0) * overlap([t0, t_end], [0, t_hold])``
        - Thermal-ramp deficit: ``P_cmd * tau_th * (exp(-t0 / tau_th) - exp(-t_end / tau_th))``

        where ``P_cmd`` is bounded in ``[0, P_full]`` and ``P_hold = f_hold * P_full``. Summing consecutive sub-steps
        over ``[0, T]`` reproduces the single-interval integral over ``[0, T]`` to floating-point precision.

        Args:
            compressor_control: ``INVERTER`` or ``ON_OFF``.
            elapsed_seconds: Run time before this interval, in s, 0 or more.
            run_duration_in_seconds: Active running time during this interval, in s, 0 or more.
            commanded_electrical_power_in_watt: Un-ramped steady-state compressor electrical power, in W, 0 or more.
            full_load_electrical_power_in_watt: Mode full-load compressor electrical power, in W, 0 or more.

        Returns:
            Start-up excess electrical energy in J, 0 or more.
        """
        if not (math.isfinite(elapsed_seconds) and elapsed_seconds >= 0.0):
            raise ValueError(f"Elapsed start-up time must be 0 s or more, got {elapsed_seconds!r} s.")
        if not (math.isfinite(run_duration_in_seconds) and run_duration_in_seconds >= 0.0):
            raise ValueError(f"Active run duration must be 0 s or more, got {run_duration_in_seconds!r} s.")
        if not (math.isfinite(commanded_electrical_power_in_watt) and commanded_electrical_power_in_watt >= 0.0):
            raise ValueError(
                f"Commanded electrical power must be 0 W or more, got {commanded_electrical_power_in_watt!r} W."
            )
        if not (math.isfinite(full_load_electrical_power_in_watt) and full_load_electrical_power_in_watt >= 0.0):
            raise ValueError(
                f"Full-load electrical power must be 0 W or more, got {full_load_electrical_power_in_watt!r} W."
            )
        if run_duration_in_seconds == 0.0 or full_load_electrical_power_in_watt == 0.0:
            return 0.0
        t_start = elapsed_seconds
        t_end = min(elapsed_seconds + run_duration_in_seconds, cls.START_UP_WINDOW_IN_SECONDS)
        if t_end <= t_start:
            return 0.0
        p_cmd = min(commanded_electrical_power_in_watt, full_load_electrical_power_in_watt)
        p_hold = cls.HOLD_POWER_SHARE_OF_FULL_LOAD[compressor_control] * full_load_electrical_power_in_watt
        t_hold = cls.HOLD_DURATION_IN_SECONDS[compressor_control]
        hold_seconds = max(0.0, min(t_end, t_hold) - t_start)
        hold_excess_in_joule = max(p_hold - p_cmd, 0.0) * hold_seconds
        tau = cls.THERMAL_TIME_CONSTANT_IN_SECONDS
        thermal_deficit_in_joule = p_cmd * tau * (math.exp(-t_start / tau) - math.exp(-t_end / tau))
        return hold_excess_in_joule + thermal_deficit_in_joule


@dataclass(frozen=True)
class StartUpPhaseState:
    """Immutable state tracking a heat pump compressor's physical start-up phase across steps.

    Replaces the capped carry-over start-up loss ledger (:class:`StartUpLossLedger` in earlier versions). When the
    compressor starts, ``active`` becomes ``True`` and ``elapsed_seconds`` advances by the compressor's active run
    time in each step until :attr:`StartUpProfile.START_UP_WINDOW_IN_SECONDS` is reached. Whenever the compressor
    stops, ``active`` becomes ``False`` and ``elapsed_seconds`` resets to ``0.0`` immediately with zero carry-over
    and zero dropped remainder.

    Because the state is immutable and held on :class:`MoreAdvancedHeatPumpHPLibState`, repeated passes of a step via
    ``i_restore_state`` always evaluate from the committed start-of-step state and never double-count.

    Args:
        active: Whether the compressor is currently inside a start-up transient window.
        elapsed_seconds: Active compressor run time elapsed since the current start began, in s.
        total_energy: Cumulative start-up excess electrical energy over the run, by mode, in J.
    """

    active: bool = False
    elapsed_seconds: float = 0.0
    total_energy: StartUpLossEnergyByMode = field(default_factory=StartUpLossEnergyByMode)

    #: Joules per kilowatt-hour, for :meth:`summary`.
    JOULES_PER_KILOWATT_HOUR: ClassVar[float] = 3.6e6

    def after_step(
        self,
        *,
        compressor_control: CompressorControl,
        runs_part_load: bool,
        mode: float,
        starts_in_step: int,
        estimated_starts_in_step: int,
        full_load_electrical_power_in_watt: float,
        steady_state_electrical_power_in_watt: float,
        compressor_running_share: float,
        thermal_ramp_share_applied: float,
        defrost_electrical_power_in_watt: float,
        defrost_share_of_running_time: float,
        minimum_running_time_in_seconds: float,
        seconds_per_timestep: float,
    ) -> Tuple[StartUpLossEnergyByMode, "StartUpPhaseState"]:
        """Return this step's start-up excess energy by mode (in J) and the state after the step.

        Args:
            compressor_control: ``INVERTER`` or ``ON_OFF``.
            runs_part_load: Whether the step length exceeds the part-load threshold (> 600 s).
            mode: Published mode of the step: 1 space heating, 2 hot water, -1 cooling, 0 off.
            starts_in_step: Total compressor starts in this step (explicit transition + estimated starts), 0 or more.
            estimated_starts_in_step: Coarse-step estimated starts (SH hysteresis cycles + DHW switch-over), 0 or more.
            full_load_electrical_power_in_watt: Mode full-load compressor electrical power, in W, 0 or more.
            steady_state_electrical_power_in_watt: Compressor step-mean steady-state electrical power (including any
                defrost compressor draw), in W, 0 or more.
            compressor_running_share: Fraction of the step the compressor runs, in ``[0, 1]``.
            thermal_ramp_share_applied: Mean thermal ramp share ``s_th`` already applied to delivered heat in this step,
                in ``(0, 1]`` (``1.0`` when no thermal ramp was applied).
            defrost_electrical_power_in_watt: Defrost compressor electricity included in
                ``steady_state_electrical_power_in_watt``, in W, 0 or more.
            defrost_share_of_running_time: Fraction of the compressor's running time spent defrosting, in ``[0, 1]``.
            minimum_running_time_in_seconds: Configured minimum run time (0 when cycling mode is off), in s, 0 or more.
            seconds_per_timestep: Step length, in s, above 0.

        Returns:
            Tuple ``(step_energy_by_mode, next_state)``.
        """
        if starts_in_step < 0 or estimated_starts_in_step < 0 or estimated_starts_in_step > starts_in_step:
            raise ValueError(
                f"Invalid start counts: starts_in_step={starts_in_step!r}, "
                f"estimated_starts_in_step={estimated_starts_in_step!r}."
            )
        if not (math.isfinite(full_load_electrical_power_in_watt) and full_load_electrical_power_in_watt >= 0.0):
            raise ValueError(
                f"Full-load electrical power must be 0 W or more, got {full_load_electrical_power_in_watt!r} W."
            )
        if not (math.isfinite(steady_state_electrical_power_in_watt) and steady_state_electrical_power_in_watt >= 0.0):
            raise ValueError(
                f"Steady-state electrical power must be 0 W or more, got {steady_state_electrical_power_in_watt!r} W."
            )
        if not (math.isfinite(compressor_running_share) and 0.0 <= compressor_running_share <= 1.0):
            raise ValueError(f"Compressor running share must lie in [0, 1], got {compressor_running_share!r}.")
        if not (math.isfinite(thermal_ramp_share_applied) and 0.0 < thermal_ramp_share_applied <= 1.0):
            raise ValueError(f"Applied thermal ramp share must lie in (0, 1], got {thermal_ramp_share_applied!r}.")
        if not (math.isfinite(seconds_per_timestep) and seconds_per_timestep > 0.0):
            raise ValueError(f"Step length must be above 0 s, got {seconds_per_timestep!r} s.")

        # Compressor off (or passive cooling): reset start-up phase immediately with zero carry-over.
        if steady_state_electrical_power_in_watt <= 0.0 or mode == 0:
            return StartUpLossEnergyByMode(), StartUpPhaseState(
                active=False, elapsed_seconds=0.0, total_energy=self.total_energy
            )

        # Pure reverse-cycle defrost step: compressor is defrosting, not warming up from cold.
        if defrost_share_of_running_time >= 1.0:
            next_elapsed = self.elapsed_seconds + seconds_per_timestep if self.active else self.elapsed_seconds
            return StartUpLossEnergyByMode(), StartUpPhaseState(
                active=self.active and next_elapsed < StartUpProfile.START_UP_WINDOW_IN_SECONDS,
                elapsed_seconds=next_elapsed,
                total_energy=self.total_energy,
            )

        tau_run = compressor_running_share if compressor_running_share > 0.0 else 1.0
        heating_tau = tau_run * (1.0 - defrost_share_of_running_time)
        non_defrost_steady_in_watt = max(steady_state_electrical_power_in_watt - defrost_electrical_power_in_watt, 0.0)
        p_cmd = (
            min(
                full_load_electrical_power_in_watt,
                non_defrost_steady_in_watt / (heating_tau * thermal_ramp_share_applied),
            )
            if heating_tau > 0.0
            else 0.0
        )

        # Fine-step continuous tracking (no coarse-step estimated starts):
        if not runs_part_load and estimated_starts_in_step == 0:
            t0 = 0.0 if starts_in_step > 0 else self.elapsed_seconds
            is_active = starts_in_step > 0 or self.active
            if not is_active:
                return StartUpLossEnergyByMode(), self
            excess_in_joule = StartUpProfile.interval_excess_energy_in_joule(
                compressor_control=compressor_control,
                elapsed_seconds=t0,
                run_duration_in_seconds=seconds_per_timestep,
                commanded_electrical_power_in_watt=p_cmd,
                full_load_electrical_power_in_watt=full_load_electrical_power_in_watt,
            )
            next_elapsed = t0 + seconds_per_timestep
            next_active = next_elapsed < StartUpProfile.START_UP_WINDOW_IN_SECONDS
        else:
            # Coarse step (dt > 600 s) or step with estimated cycling/switch-over starts:
            t_active = tau_run * seconds_per_timestep
            explicit_starts = starts_in_step - estimated_starts_in_step
            excess_in_joule = 0.0
            if starts_in_step == 0:
                if self.active and self.elapsed_seconds < StartUpProfile.START_UP_WINDOW_IN_SECONDS:
                    excess_in_joule = StartUpProfile.interval_excess_energy_in_joule(
                        compressor_control=compressor_control,
                        elapsed_seconds=self.elapsed_seconds,
                        run_duration_in_seconds=t_active,
                        commanded_electrical_power_in_watt=p_cmd,
                        full_load_electrical_power_in_watt=full_load_electrical_power_in_watt,
                    )
                    next_elapsed = self.elapsed_seconds + t_active
                    next_active = next_elapsed < StartUpProfile.START_UP_WINDOW_IN_SECONDS
                else:
                    return StartUpLossEnergyByMode(), self
            else:
                if explicit_starts > 0:
                    excess_in_joule += explicit_starts * StartUpProfile.interval_excess_energy_in_joule(
                        compressor_control=compressor_control,
                        elapsed_seconds=0.0,
                        run_duration_in_seconds=t_active,
                        commanded_electrical_power_in_watt=p_cmd,
                        full_load_electrical_power_in_watt=full_load_electrical_power_in_watt,
                    )
                if estimated_starts_in_step > 0:
                    per_start_duration = max(t_active / starts_in_step, minimum_running_time_in_seconds)
                    if minimum_running_time_in_seconds <= 0.0 and not runs_part_load:
                        per_start_duration = StartUpProfile.START_UP_WINDOW_IN_SECONDS
                    excess_in_joule += estimated_starts_in_step * StartUpProfile.interval_excess_energy_in_joule(
                        compressor_control=compressor_control,
                        elapsed_seconds=0.0,
                        run_duration_in_seconds=per_start_duration,
                        commanded_electrical_power_in_watt=p_cmd,
                        full_load_electrical_power_in_watt=full_load_electrical_power_in_watt,
                    )
                if estimated_starts_in_step > 0:
                    next_elapsed = StartUpProfile.START_UP_WINDOW_IN_SECONDS
                    next_active = False
                else:
                    next_elapsed = t_active
                    next_active = next_elapsed < StartUpProfile.START_UP_WINDOW_IN_SECONDS

        # Hard physical ceiling: total compressor electrical draw never exceeds full load in the mode.
        headroom_in_watt = max(full_load_electrical_power_in_watt - steady_state_electrical_power_in_watt, 0.0)
        booked_in_joule = min(excess_in_joule, headroom_in_watt * seconds_per_timestep)
        step_energy = StartUpLossEnergyByMode().plus(mode=mode, energy_in_joule=booked_in_joule)
        return step_energy, StartUpPhaseState(
            active=next_active,
            elapsed_seconds=next_elapsed,
            total_energy=self.total_energy.combined_with(step_energy),
        )

    def summary(self) -> str:
        """Return one line of the run's start-up excess electricity by mode, in kWh."""
        per_kwh = 1.0 / self.JOULES_PER_KILOWATT_HOUR
        e = self.total_energy
        return (
            f"start-up phase excess electricity {e.total_in_joule * per_kwh:.3f} kWh "
            f"(space heating {e.space_heating_in_joule * per_kwh:.3f}, "
            f"hot water {e.hot_water_in_joule * per_kwh:.3f}, "
            f"cooling {e.cooling_in_joule * per_kwh:.3f} kWh)"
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
