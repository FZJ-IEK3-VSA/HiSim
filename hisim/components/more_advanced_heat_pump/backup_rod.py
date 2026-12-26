"""The electric backup heating rod inside the heat pump, which lifts the water beyond the compressor's limits.

:class:`BackupHeatingRod` holds the rod's rated electrical power and decides, per step, how much heat it adds at a COP
of 1: where the outlet the circuit needs without the energy manager's raise exceeds the compressor's maximal outlet,
or — when the space-heating L1 controller releases it on a sustained shortfall (:func:`next_backup_rod_release`,
:class:`BackupRodReleaseState`) — where that unraised request exceeds the compressor's thermal capacity.
:class:`RodHeatingCircuit` is one circuit's request, with both the raised and the unraised outlet.
:class:`RodAssistedHeating` is the resulting step shared between the compressor and the rod: the heat and electricity
of each, the averaged flow and the outlet the circuit publishes.
"""

import math
from dataclasses import dataclass
from typing import ClassVar, NamedTuple, Optional

from hisim import hydronics
from hisim.subcomponents.base import Subcomponent


class BackupRodReleaseState(NamedTuple):
    """The shortfall timer and release signal the space-heating L1 controller holds for the backup heating rod.

    For example, after 600 s of heating below the unraised switch-on point with a 600 s minimum running time, the next
    60 s step holds ``BackupRodReleaseState(shortfall_time_in_seconds=660.0, backup_rod_released=True)``.
    """

    #: Elapsed time the buffer's start-of-step temperature has stayed below the unraised switch-on point while heating, in s.
    shortfall_time_in_seconds: float
    #: Whether the controller releases the heat pump's backup heating rod to cover a capacity shortfall.
    backup_rod_released: bool


def next_backup_rod_release(
    *,
    shortfall_time_in_seconds: float,
    backup_rod_released: bool,
    heating_without_raise: bool,
    heat_pump_heating_space: bool,
    water_temperature_in_celsius: float,
    unraised_switch_on_in_celsius: float,
    minimum_running_time_in_seconds: float,
    seconds_per_timestep: float,
) -> BackupRodReleaseState:
    """Return the updated shortfall timer and backup-rod release flag for one pass of the space-heating L1 controller.

    While the controller heats on its own unraised need, the heat pump is actually heating the space-heating circuit
    (not charging hot water or locked in its minimum idle time) and the buffer's start-of-step temperature stays below
    the unraised switch-on point, the shortfall timer accumulates ``seconds_per_timestep``. Once the buffer has already
    stayed below the unraised switch-on point for at least ``minimum_running_time_in_seconds`` of prior heating
    (strictly positive elapsed time, so a single coarse step on a cold return after a hot-water charge never fires the
    rod on step 0), the controller releases the backup rod. As soon as heating ends, hot water takes over or the
    buffer reaches the unraised switch-on point, the timer resets to 0 s and the release ends.

    For example, with a 600 s minimum running time:
    - at 60 s, ten steps below the unraised switch-on point accumulate 600 s without releasing, and the eleventh step
      releases the rod (entering elapsed time beyond 600 s);
    - at 900 s, the first step below the unraised switch-on point runs the compressor alone (0 s prior shortfall), and
      only if the buffer still starts below the switch-on point on the next step (900 s >= 600 s) is the rod released.

    Args:
        shortfall_time_in_seconds: Elapsed shortfall time committed at the start of the step, in s, 0 or more.
        backup_rod_released: Whether the release was already active at the start of the step.
        heating_without_raise: Whether the controller is heating on its own unraised need (excludes PV-only raises).
        heat_pump_heating_space: Whether the heat pump is actually running space heating (not DHW or idle lockout).
        water_temperature_in_celsius: Buffer temperature at the start of the step, in °C.
        unraised_switch_on_in_celsius: Space-heating switch-on temperature without any energy-manager raise, in °C.
        minimum_running_time_in_seconds: Heat pump minimum running time, in s, 0 or more.
        seconds_per_timestep: Simulation step length, in s, above 0.

    Returns:
        The next shortfall timer and release signal.

    Raises:
        ValueError: If the shortfall timer or minimum running time is negative or non-finite, or the step length is not
            finite and positive.
    """
    if not (math.isfinite(shortfall_time_in_seconds) and shortfall_time_in_seconds >= 0.0):
        raise ValueError(f"Shortfall time must be a finite duration of 0 s or more, got {shortfall_time_in_seconds!r} s.")
    if not (math.isfinite(minimum_running_time_in_seconds) and minimum_running_time_in_seconds >= 0.0):
        raise ValueError(
            f"Minimum running time must be a finite duration of 0 s or more, got {minimum_running_time_in_seconds!r} s."
        )
    if not (math.isfinite(seconds_per_timestep) and seconds_per_timestep > 0.0):
        raise ValueError(f"Step length must be a finite duration above 0 s, got {seconds_per_timestep!r} s.")
    below_unraised_switch_on = (
        heating_without_raise
        and heat_pump_heating_space
        and water_temperature_in_celsius < unraised_switch_on_in_celsius
    )
    if not below_unraised_switch_on:
        return BackupRodReleaseState(shortfall_time_in_seconds=0.0, backup_rod_released=False)
    sustained_beyond_minimum_running_time = (
        shortfall_time_in_seconds > 0.0 and shortfall_time_in_seconds >= minimum_running_time_in_seconds
    )
    return BackupRodReleaseState(
        shortfall_time_in_seconds=shortfall_time_in_seconds + seconds_per_timestep,
        backup_rod_released=backup_rod_released or sustained_beyond_minimum_running_time,
    )


class RodHeatingCircuit(NamedTuple):
    """One heating circuit's request to the compressor and its backup heating rod for one step.

    The raised required outlet is the outlet the L1 controller asks for with the energy manager's raise. The required
    outlet without the raise is what the same controller would ask for without it; both are equal when nothing is
    raised. The rod covers only a shortfall against the second outlet, while the compressor may charge towards the
    first, up to its maximal outlet.
    """

    #: The fraction of the step the request asks for at full load, from 0 to 1.
    part_load_ratio: float
    #: The circuit's flow at full load, in kg/s.
    mass_flow_in_kg_per_second: float
    #: The circuit's return temperature, in °C.
    return_temperature_in_celsius: float
    #: The outlet the step asks for, including the energy manager's raise, in °C.
    required_outlet_temperature_in_celsius: float
    #: The outlet the step would ask for without the raise, in °C.
    required_outlet_temperature_without_raise_in_celsius: float
    #: Optional cold emitter return temperature entering a mixed buffer, in °C, when colder than the buffer return.
    #: Lets the compressor preheat the emitter return up to its maximal outlet while the downstream inline rod adds
    #: only the lift above that limit, instead of starving the compressor once the mixed buffer sits above the limit.
    emitter_return_temperature_in_celsius: Optional[float] = None


@dataclass(frozen=True)
class RodAssistedHeating:
    """One heating circuit's step shared between the compressor and the backup heating rod.

    The compressor delivers what it can at its COP, the rod adds the missing heat at a COP of 1, and the circuit's water
    carries both. The flow and outlet are what the circuit publishes: the averaged flow (the full-load flow times the
    part-load ratio) at the outlet that flow reaches with the delivered heat. For example, a whole step of 0.4 kg/s from
    60 °C to 65 °C whose compressor stops at 62 °C delivers 3344 W from the compressor and 5016 W from the rod, at
    0.4 kg/s and 65 °C. A step that runs nothing has no flow, no heat and no electricity, its outlet is its return and
    its COP 0.
    """

    #: The heat the compressor delivers, in W.
    compressor_thermal_power_in_watt: float
    #: The electricity the compressor draws for it, in W.
    compressor_electrical_power_in_watt: float
    #: The electricity the backup heating rod draws, in W; it is also the rod's heat (COP 1).
    heating_rod_electrical_power_in_watt: float
    #: The fraction of the step the compressor runs, from 0 to 1: 1 on a modulated step at or above the compressor's
    #: minimum output, and the cycling fraction below it or on a part-loaded full-output step. Drives the fixed-speed
    #: brine circulation pump at its rated power while the compressor runs.
    compressor_running_share: float
    #: The compressor's delivered heat as a share of its thermal capacity, ``min(P / P_cap, 1)``, from 0 to 1.
    compressor_capacity_share: float
    #: The circuit's averaged mass flow, in kg/s.
    mass_flow_in_kg_per_second: float
    #: The circuit's outlet temperature, in °C.
    outlet_temperature_in_celsius: float

    @property
    def thermal_power_in_watt(self) -> float:
        """Return the heat the circuit's water carries, the compressor's and the rod's, in W."""
        return self.compressor_thermal_power_in_watt + self.heating_rod_electrical_power_in_watt

    @property
    def electrical_power_in_watt(self) -> float:
        """Return the electricity of the compressor and the rod, in W."""
        return self.compressor_electrical_power_in_watt + self.heating_rod_electrical_power_in_watt

    @property
    def cop(self) -> float:
        """Return the circuit's coefficient of performance with the rod, heat over electricity; 0 without electricity.

        For example, 3344 W from the compressor at a COP of 2.5 and 5016 W from the rod give 8360 W for 6353.6 W, a COP
        of 1.32.
        """
        electrical_power_in_watt = self.electrical_power_in_watt
        if electrical_power_in_watt <= 0.0:
            return 0.0
        return self.thermal_power_in_watt / electrical_power_in_watt


@dataclass(frozen=True)
class BackupHeatingRod(Subcomponent):
    """The electric backup heating rod inside the heat pump: it adds the heat the compressor cannot, at a COP of 1.

    Real air/water and brine/water units ship with an electric heating element for the coldest days. The rod heats the
    same water as the compressor and runs only where the outlet required without the energy manager's raise exceeds the
    compressor's maximal outlet: the heat pump's configured maximal space-heating supply temperature in space heating,
    and the compressor's hot-water outlet ceiling in hot water. The compressor lifts the circuit's flow to its maximal
    outlet, and the rod lifts it on to that unraised outlet, ``m c (T_unraised - T_max)``. A raise the compressor
    cannot reach is capped at its maximal outlet instead.

    By default the rod does not fill a request above the compressor's capacity (owner decision D11 of 2026-11-26): the
    heat pump holds its outlet at a set point, so a cold return after a hot-water charge asks for far more than the
    house needs, and filling that transient gap would run the rod where no real unit's rod runs. When the L1
    space-heating controller detects a sustained shortfall below the unraised switch-on point longer than the minimum
    running time (:func:`next_backup_rod_release`, beads hisim-heat-pump-rod-release-12c3 and
    hisim-heat-pump-model-rework-fpqz.8), it releases the capacity-shortfall trigger (``capacity_shortfall_released``),
    and the rod adds ``min(max(Q_unraised - Q_compressor, 0), P_rod)`` up to its rated power. Without that release,
    what the compressor cannot deliver below its maximal outlet is not delivered, and the circuit's outlet falls short.

    The decision is one of energy over the whole step (:meth:`heating`): the compressor runs at its full output for as
    much of the step as the raised request needs, and the rod covers only the part of the unraised request the
    compressor could not deliver even at unlimited capacity, the heat beyond its maximal outlet,
    ``E_rod = min(Q_unraised - m c (T_max - T_return) dt, P_rod dt)``. What the rod cannot cover either is not
    delivered. Its electricity is the heat pump's output ``ElectricalInputPowerHeatingRod`` with its own energy port;
    the rod is no part of the EN 14825 rating or the SCOP calibration.

    Source of the default rating (:attr:`DEFAULT_LARGEST_RATED_ELECTRICAL_POWER_IN_WATT`, spec §3.1): the residential
    indoor units of the main manufacturers carry one element class of 6 or 9 kW, switchable in 3 kW stages by the
    installer (Vaillant uniTOWER plus / VWZ MEH 97: 9 kW; Viessmann Vitocal 250-A: 9 kW in 3/6/9 kW stages; Daikin
    Altherma 3: 3, 6 or 9 kW; Bosch Compress 7000i AW: 9 kW; Stiebel Eltron HPA-O and WPL: 8.8 kW), and the installer's
    stage setting keeps the rod below the compressor's rated heat; the heat pump's sizing law takes the smaller of the
    two.

    Attributes:
        rated_electrical_power_in_watt: The rod's rated electrical power, in W, 0 or more; 0 is a heat pump without one.
    """

    rated_electrical_power_in_watt: float

    #: The rod's rated electrical power where the heat pump's rated thermal power is larger, in W: the 9 kW element
    #: class of the residential indoor units (see the class docstring).
    DEFAULT_LARGEST_RATED_ELECTRICAL_POWER_IN_WATT: ClassVar[float] = 9000.0

    def __post_init__(self) -> None:
        """Refuse a rated power that is negative or not finite, which would book negative or infinite electricity.

        Raises:
            ValueError: If the rated power is negative, infinite or not a number.
        """
        if not math.isfinite(self.rated_electrical_power_in_watt) or self.rated_electrical_power_in_watt < 0.0:
            raise ValueError(
                "The backup heating rod's rated electrical power must be a finite number of watts, 0 or more, got "
                f"{self.rated_electrical_power_in_watt}."
            )

    @staticmethod
    def outlet_aim_temperature_in_celsius(
        *,
        required_outlet_temperature_in_celsius: float,
        required_outlet_temperature_without_raise_in_celsius: float,
        compressor_maximal_outlet_temperature_in_celsius: float,
    ) -> float:
        """Return the outlet a raised circuit aims at, capped at the compressor's limit and floored at its own need, in °C.

        The compressor charges towards the raised outlet but never above its maximal outlet, and the rod lifts only to
        the outlet the circuit would need without the raise. For example, a 75 °C raised outlet, a 68 °C unraised
        outlet and a 69 °C compressor limit give 69 °C; with a 71 °C unraised outlet they give 71 °C.

        Args:
            required_outlet_temperature_in_celsius: The raised outlet the controller asks for, in °C.
            required_outlet_temperature_without_raise_in_celsius: The outlet without the raise, in °C.
            compressor_maximal_outlet_temperature_in_celsius: The compressor's maximal outlet, in °C.

        Returns:
            The outlet the compressor and the rod together aim at, in °C.
        """
        return max(
            required_outlet_temperature_without_raise_in_celsius,
            min(required_outlet_temperature_in_celsius, compressor_maximal_outlet_temperature_in_celsius),
        )

    def heating(
        self,
        circuit: RodHeatingCircuit,
        *,
        compressor_thermal_capacity_in_watt: float,
        compressor_maximal_outlet_temperature_in_celsius: float,
        compressor_cop: float,
        compressor_minimum_thermal_power_in_watt: Optional[float] = None,
        capacity_shortfall_released: bool = False,
    ) -> RodAssistedHeating:
        """Return a heating circuit's step shared between the compressor and the rod.

        All powers are averages over the step. The compressor's request is the part-load ratio's share of the full-load
        heat at the raised outlet, ``P_req = r m c (T_raised - T_return)``. What the averaged flow carries up to the
        compressor's maximal outlet is ``P_outlet = r m c (min(T_max, T_raised) - T_return)``, at least 0, and the
        compressor's most over the whole step is the smaller of that and its capacity,
        ``P_cmax = min(P_cap, P_outlet)``. The compressor delivers ``P_comp = min(P_req, P_cmax)``. The rod's request
        is the same share of the full-load heat at the unraised outlet, ``P_own = r m c (T_unraised - T_return)``; by
        default (``capacity_shortfall_released=False``) it adds ``min(max(P_own - P_outlet, 0), P_rod)`` and never
        covers the raised part of a target or a request above the capacity. When the L1 space-heating controller
        releases the rod on a sustained shortfall (``capacity_shortfall_released=True``), it adds
        ``min(max(P_own - P_comp, 0), P_rod)``, covering both any capacity shortfall and any outlet-limit lift up to
        the unraised outlet without double-counting or covering a PV raise. The circuit publishes the averaged flow
        ``r m`` at :meth:`outlet_aim_temperature_in_celsius`, or at the lower outlet the delivered heat reaches.

        Two distinct compressor shares are reported: ``compressor_capacity_share`` is ``min(P / P_cap, 1)``, the
        compressor's delivered heat as a share of its thermal capacity; ``compressor_running_share`` is the fraction of
        the step the compressor runs, which drives the fixed-speed brine circulation pump at its rated power while the
        compressor runs. When ``compressor_minimum_thermal_power_in_watt`` is given (space heating), the compressor
        runs continuously (share 1) whenever its delivered power reaches ``min(P_min, P_full_out)`` (including any
        modulated step between ``P_min`` and ``P_cap``) and cycles at ``P / min(P_min, P_full_out)`` below it. When
        ``compressor_minimum_thermal_power_in_watt`` is ``None`` (a full-output step such as hot water), the share is
        ``min(P / P_full_out, 1)``. Whenever the compressor delivers no heat, both shares are 0.

        For example, 0.4 kg/s from a 60 °C return to a 65 °C unraised outlet (8360 W), a compressor of 8 kW capacity
        whose maximal outlet is 62 °C at a COP of 2.5, and a 9 kW rod: at ratio 1 the compressor delivers 3344 W for
        1337.6 W and the rod 5016 W; at ratio 0.4 the compressor delivers 1337.6 W up to its 62 °C limit and the rod
        the other 2006.4 W to 65 °C, at 0.16 kg/s. With a 75 °C raised outlet and the same unraised 65 °C outlet, the
        rod still adds only the lift to 65 °C and the published outlet stays at 65 °C. With a 6 kW compressor that
        reaches 75 °C, ``capacity_shortfall_released=True`` lets the rod add the 2360 W shortfall to reach 65 °C.

        Args:
            circuit: The step's flow, return temperature, part-load ratio and raised and unraised outlets.
            compressor_thermal_capacity_in_watt: The compressor's thermal capacity at the step's temperatures, in W.
            compressor_maximal_outlet_temperature_in_celsius: The compressor's maximal outlet, in °C.
            compressor_cop: The compressor's COP at its own outlet, the lower of the raised and the maximal outlet,
                dimensionless; above 0 wherever the compressor delivers heat.
            compressor_minimum_thermal_power_in_watt: The lowest thermal power the compressor holds before it cycles,
                in W, 0 or more; ``None`` for a non-modulating full-output step (such as hot water).
            capacity_shortfall_released: Whether the L1 controller released the rod to cover a capacity shortfall
                below the compressor's maximal outlet.

        Returns:
            The step's heat, electricity, shares, flow and outlet.

        Raises:
            ValueError: If the unraised outlet lies above the raised one, the minimum thermal power is negative, or the
                compressor delivers heat at a COP of 0 or less, which would book infinite or negative electricity.
        """
        if circuit.required_outlet_temperature_without_raise_in_celsius > circuit.required_outlet_temperature_in_celsius:
            raise ValueError(
                "A heating circuit's outlet without the raise is at most its raised outlet, got "
                f"{circuit.required_outlet_temperature_without_raise_in_celsius} °C above "
                f"{circuit.required_outlet_temperature_in_celsius} °C."
            )
        if compressor_minimum_thermal_power_in_watt is not None and not compressor_minimum_thermal_power_in_watt >= 0.0:
            raise ValueError(
                "The compressor's minimum thermal power must be 0 W or more, got "
                f"{compressor_minimum_thermal_power_in_watt} W."
            )
        heat_per_kelvin_in_watt_per_kelvin = (
            circuit.mass_flow_in_kg_per_second * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K
        )
        requested_heat_in_watt = circuit.part_load_ratio * heat_per_kelvin_in_watt_per_kelvin * max(
            circuit.required_outlet_temperature_in_celsius - circuit.return_temperature_in_celsius, 0.0
        )
        requested_heat_without_raise_in_watt = circuit.part_load_ratio * heat_per_kelvin_in_watt_per_kelvin * max(
            circuit.required_outlet_temperature_without_raise_in_celsius - circuit.return_temperature_in_celsius, 0.0
        )
        mass_flow_averaged_in_kg_per_second = circuit.part_load_ratio * circuit.mass_flow_in_kg_per_second
        if requested_heat_in_watt <= 0.0:
            # Nothing requested: the step runs nothing (ratio 0), or its water passes at no lift.
            return RodAssistedHeating(
                compressor_thermal_power_in_watt=0.0,
                compressor_electrical_power_in_watt=0.0,
                heating_rod_electrical_power_in_watt=0.0,
                compressor_running_share=0.0,
                compressor_capacity_share=0.0,
                mass_flow_in_kg_per_second=mass_flow_averaged_in_kg_per_second,
                outlet_temperature_in_celsius=circuit.return_temperature_in_celsius,
            )
        full_flow_heat_up_to_maximal_outlet_in_watt = max(
            heat_per_kelvin_in_watt_per_kelvin
            * (
                min(compressor_maximal_outlet_temperature_in_celsius, circuit.required_outlet_temperature_in_celsius)
                - circuit.return_temperature_in_celsius
            ),
            0.0,
        )
        heat_up_to_maximal_outlet_in_watt = (
            circuit.part_load_ratio * full_flow_heat_up_to_maximal_outlet_in_watt
        )
        # When a mixed buffer sits near or above the compressor's outlet limit because the backup rod holds the
        # supply at a high heating-curve setpoint, the radiators still return colder water below the limit. In a real
        # unit with an inline downstream rod, the compressor first lifts that cold emitter return up to its maximal
        # outlet and the rod adds only the lift above the limit (up to the rod's rated power, so zero rod never
        # pushes the compressor above its limit).
        emitter_return_in_celsius = circuit.emitter_return_temperature_in_celsius
        if (
            emitter_return_in_celsius is not None
            and self.rated_electrical_power_in_watt > 0.0
            and circuit.required_outlet_temperature_without_raise_in_celsius
            > compressor_maximal_outlet_temperature_in_celsius
            and emitter_return_in_celsius
            < min(circuit.return_temperature_in_celsius, compressor_maximal_outlet_temperature_in_celsius)
            and requested_heat_without_raise_in_watt > 0.0
        ):
            total_lift_from_emitter_in_kelvin = (
                circuit.required_outlet_temperature_without_raise_in_celsius - emitter_return_in_celsius
            )
            rod_lift_above_maximal_in_kelvin = (
                circuit.required_outlet_temperature_without_raise_in_celsius
                - compressor_maximal_outlet_temperature_in_celsius
            )
            compressor_lift_from_emitter_in_kelvin = (
                compressor_maximal_outlet_temperature_in_celsius - emitter_return_in_celsius
            )
            rod_lift_heat_in_watt = (
                requested_heat_without_raise_in_watt
                * rod_lift_above_maximal_in_kelvin
                / total_lift_from_emitter_in_kelvin
            )
            rod_lift_covered_in_watt = min(rod_lift_heat_in_watt, self.rated_electrical_power_in_watt)
            preheat_up_to_maximal_outlet_in_watt = (
                rod_lift_covered_in_watt
                * compressor_lift_from_emitter_in_kelvin
                / rod_lift_above_maximal_in_kelvin
            )
            heat_up_to_maximal_outlet_in_watt = max(
                heat_up_to_maximal_outlet_in_watt,
                preheat_up_to_maximal_outlet_in_watt,
            )
            if circuit.part_load_ratio > 0.0:
                full_flow_heat_up_to_maximal_outlet_in_watt = max(
                    full_flow_heat_up_to_maximal_outlet_in_watt,
                    preheat_up_to_maximal_outlet_in_watt / circuit.part_load_ratio,
                )
        compressor_maximal_heat_in_watt = max(min(compressor_thermal_capacity_in_watt, heat_up_to_maximal_outlet_in_watt), 0.0)
        compressor_heat_in_watt = min(requested_heat_in_watt, compressor_maximal_heat_in_watt)
        compressor_full_output_heat_in_watt = max(
            min(compressor_thermal_capacity_in_watt, full_flow_heat_up_to_maximal_outlet_in_watt), 0.0
        )
        rod_baseline_in_watt = (
            compressor_heat_in_watt if capacity_shortfall_released else heat_up_to_maximal_outlet_in_watt
        )
        rod_heat_in_watt = min(
            max(requested_heat_without_raise_in_watt - rod_baseline_in_watt, 0.0),
            self.rated_electrical_power_in_watt,
        )
        outlet_aim_in_celsius = self.outlet_aim_temperature_in_celsius(
            required_outlet_temperature_in_celsius=circuit.required_outlet_temperature_in_celsius,
            required_outlet_temperature_without_raise_in_celsius=(
                circuit.required_outlet_temperature_without_raise_in_celsius
            ),
            compressor_maximal_outlet_temperature_in_celsius=compressor_maximal_outlet_temperature_in_celsius,
        )
        heat_to_outlet_aim_in_watt = circuit.part_load_ratio * heat_per_kelvin_in_watt_per_kelvin * max(
            outlet_aim_in_celsius - circuit.return_temperature_in_celsius, 0.0
        )
        delivered_heat_in_watt = min(compressor_heat_in_watt + rod_heat_in_watt, heat_to_outlet_aim_in_watt)
        outlet_in_celsius = circuit.return_temperature_in_celsius + delivered_heat_in_watt / (
            mass_flow_averaged_in_kg_per_second * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K
        )
        # The heat the published flow carries, so the booked heat is exactly the flow's; the compressor books the rest.
        carried_heat_in_watt = hydronics.circuit_power_w(
            mass_flow_kg_per_s=mass_flow_averaged_in_kg_per_second,
            t_supply_c=outlet_in_celsius,
            t_return_c=circuit.return_temperature_in_celsius,
        )
        compressor_heat_in_watt = max(carried_heat_in_watt - rod_heat_in_watt, 0.0)
        if compressor_heat_in_watt > 0.0 and not compressor_cop > 0.0:
            raise ValueError(
                f"A running compressor needs a coefficient of performance above 0 to book its electricity, got "
                f"{compressor_cop} for {compressor_heat_in_watt} W of heat."
            )
        cycling_base_power_in_watt = (
            compressor_full_output_heat_in_watt
            if compressor_minimum_thermal_power_in_watt is None
            else min(compressor_minimum_thermal_power_in_watt, compressor_full_output_heat_in_watt)
        )
        if compressor_heat_in_watt <= 0.0:
            compressor_running_share = 0.0
        elif cycling_base_power_in_watt <= 0.0:
            compressor_running_share = 1.0
        else:
            compressor_running_share = min(compressor_heat_in_watt / cycling_base_power_in_watt, 1.0)
        compressor_capacity_share = (
            min(compressor_heat_in_watt / compressor_thermal_capacity_in_watt, 1.0)
            if compressor_thermal_capacity_in_watt > 0.0
            else 0.0
        )
        return RodAssistedHeating(
            compressor_thermal_power_in_watt=compressor_heat_in_watt,
            compressor_electrical_power_in_watt=compressor_heat_in_watt / compressor_cop if compressor_heat_in_watt else 0.0,
            heating_rod_electrical_power_in_watt=rod_heat_in_watt,
            compressor_running_share=compressor_running_share,
            compressor_capacity_share=compressor_capacity_share,
            mass_flow_in_kg_per_second=mass_flow_averaged_in_kg_per_second,
            outlet_temperature_in_celsius=outlet_in_celsius,
        )
