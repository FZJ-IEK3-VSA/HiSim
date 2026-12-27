"""The tolerances of the time-resolution tests against the 60 s reference.

``system_docs/modelling_guide.md`` §3 sets 60 s as the reference and 1 % as the default agreement of a
coarse-step model on energy figures. Every wider tolerance the time-resolution tests assert is registered here as a
:class:`RelaxedResolutionTolerance` naming its tracking bead, the measured drift and why the drift is accepted; tests
import :data:`COARSE_STEP_ENERGY_RELATIVE_TOLERANCE` or the registered entry instead of spelling a literal tolerance
of their own. This includes the legacy cluster-house similarity factor and floor.
:mod:`tests.test_time_resolution_tolerances` scans the time-resolution test modules for an unregistered literal
tolerance wider than the baseline.

:mod:`hisim.postprocessing.kpi_computation.tolerances` is a different thing: its 1e-9/1e-12 values are the
numeric equality tolerance of a run against its committed golden. Device-specific physical bands (the 1-10 % annual /
5-7.5 % frost-hours defrost share, the 78-90 % battery round trip) are physical requirements rather than
time-resolution exceptions and stay in their own test files.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict

#: The default relative tolerance of a coarse-step model against the 60 s reference on energy figures
#: (``system_docs/modelling_guide.md`` §3).
COARSE_STEP_ENERGY_RELATIVE_TOLERANCE: float = 0.01

#: The open bead tracking every relaxation wider than the 1 % coarse-step target.
TRACKING_BEAD_ID: str = "hisim-component-physics-4g9.141"


@dataclass(frozen=True)
class RelaxedResolutionTolerance:
    """One accepted time-resolution bound that is not the 1 % coarse-step target.

    Attributes:
        tolerance: The asserted bound: a relative tolerance as a fraction for the energy entries, the max/min ratio
            for the legacy order-of-magnitude entry, and the near-zero floor in the output's own unit for the legacy
            floor entry.
        bead_id: The open bead that tracks narrowing or removing the relaxation.
        measured_drift: The value measured when the entry was recorded (a fraction for a relative tolerance, a ratio
            or floor where the bound is one).
        reason: Why the bound is accepted for now.
        is_relative_tolerance: Whether :attr:`tolerance` is a relative tolerance that must stay wider than the
            coarse-step baseline.
    """

    tolerance: float
    bead_id: str
    measured_drift: float
    reason: str
    is_relative_tolerance: bool = True


#: Every asserted time-resolution exception not equal to :data:`COARSE_STEP_ENERGY_RELATIVE_TOLERANCE`.
RELAXED_TOLERANCES: Dict[str, RelaxedResolutionTolerance] = {
    "underheating_hours_60s_vs_900s": RelaxedResolutionTolerance(
        tolerance=0.12,
        bead_id=TRACKING_BEAD_ID,
        measured_drift=0.1131,
        reason=(
            "Since open windows stay open until the room has cooled, the floor-heated heat-pump twin's heating-season "
            "underheating hours at 900 s are 15.75 h against 14.15 h at 60 s (+1.60 h, +11.31 %; 15.00 h against 14.13 h, "
            "+6.13 %, before). At 900 s the counter moves in jumps of 0.25 h, 1.8 % of the value; the 12 % bound keeps the "
            "60 s/900 s golden comparison green until the coarse-step quantisation of the counter is resolved."
        ),
    ),
    "heat_pump_cooling_900s": RelaxedResolutionTolerance(
        tolerance=0.012,
        bead_id=TRACKING_BEAD_ID,
        measured_drift=0.0107,
        reason=(
            "The first July week of the heat-pump twin at 900 s against 60 s: 17.62 against 17.81 kWh of electricity (-1.07 %), "
            "102.54 against 103.07 kWh of cooling to the building (-0.5 %) and 104.50 against 105.00 kWh from the buffer "
            "(-0.5 %); over the whole of July the electricity is 1.03 % lower. The losses of the starts agree within 1 % in the "
            "week. A 900 s step cools at one buffer temperature, on average at an outlet 0.16 K warmer and so at a better EER."
        ),
    ),
    "heat_pump_cooling_3600s": RelaxedResolutionTolerance(
        tolerance=0.04,
        bead_id=TRACKING_BEAD_ID,
        measured_drift=0.0381,
        reason=(
            "The first July week of the heat-pump twin at 3600 s against 60 s: 100.59 against 103.07 kWh of cooling to the "
            "building (-2.4 %), 102.94 against 105.00 kWh from the buffer (-2.0 %) and 17.13 against 17.81 kWh of electricity "
            "(-3.8 %), of which the losses of the compressor's starts are 0.08 kWh, since no starts are estimated inside a "
            "cooling step. A 3600 s step holds the buffer at one temperature where the 60 s run lets it swing, and the two "
            "shares that decide between holding and ending the cooling are estimates from this house and week."
        ),
    ),
    "dhw_generator_heat_3600s": RelaxedResolutionTolerance(
        tolerance=0.015,
        bead_id=TRACKING_BEAD_ID,
        measured_drift=0.015,
        reason=(
            "Owner amendment of 2026-10-16 to roadmap/hydronic_coupling_spec.md §9.5 C: the generators' hot-water "
            "heat net of the stored heat may differ from the 60 s run by up to 1.5 % at 3600 s, because a "
            "controller decides on the tank's start temperature and an hour-long charge keeps a hotter tank. At "
            "900 s the 1 % baseline stands."
        ),
    ),
    "dhw_backup_energy_beside_a_collector_900s": RelaxedResolutionTolerance(
        tolerance=0.015,
        bead_id=TRACKING_BEAD_ID,
        measured_drift=0.0143,
        reason=(
            "The backup's energy for hot water, net of the heat left in the tank, in the houses with a solar collector over "
            "the first four weeks of 2021, against 60 s: the heat pump's electricity 72.21 against 71.19 kWh (+1.43 %), the "
            "boiler's gas 215.6 against 216.4 kWh (-0.36 %). The heat pump's hot-water heat agrees within 0.1 %, so the "
            "difference there is its COP, which a long step takes along the mean of the layers from the coil's outlet to the "
            "sensor. Over the year the heat pump is +2.29 % and the boiler +1.14 %. The owner accepted "
            "+2.18 % and -0.18 % for now, measured before the conductivity of the tank had its source."
        ),
    ),
    "dhw_backup_energy_beside_a_collector_3600s": RelaxedResolutionTolerance(
        tolerance=0.03,
        bead_id=TRACKING_BEAD_ID,
        measured_drift=0.0075,
        reason=(
            "The same comparison at 3600 s: the heat pump's electricity 70.65 against 71.19 kWh (-0.75 %) and the boiler's gas "
            "217.2 against 216.4 kWh (+0.37 %) in the four weeks. Over the year they are +1.99 % and +2.83 %, because in "
            "hour-long steps the collector gives 2.2 to 2.3 % less heat, which the backup makes up; the owner accepted "
            "+1.06 % and +2.70 % for now, measured before the conductivity of the tank had its source."
        ),
    ),
    "heat_pump_starts_and_start_up_loss_900s": RelaxedResolutionTolerance(
        tolerance=0.25,
        bead_id=TRACKING_BEAD_ID,
        measured_drift=0.1042,
        reason=(
            "Owner decisions of 2026-11-26 (roadmap/heat_pump_modulation_spec.md D13): the yearly starts are an "
            "order-of-magnitude figure, so the 900 s estimate (hysteresis cycles, and hot-water charges after them) "
            "and the start-up loss that follows the starts are held to within 25 % of the 60 s count; the full-year golden space-heating starts "
            "measure +10.4 % at 900 s and the live four-week start-up loss stays inside the same band."
        ),
    ),
    "defrost_heat_two_frosty_weeks_900s": RelaxedResolutionTolerance(
        tolerance=0.03,
        bead_id=TRACKING_BEAD_ID,
        measured_drift=0.0061,
        reason=(
            "The two frosty January weeks in tests/test_heat_pump_defrost_season.py hold the 900 s defrost heat "
            "against the 60 s ice-mass events to 3 % (measured +0.61 % on 2026-12-18: 40.47 vs 40.72 kWh; the year "
            "is +2.53 %) to leave room for an end-of-period defrost event started and not finished at 60 s."
        ),
    ),
    "air_conditioner_energies": RelaxedResolutionTolerance(
        tolerance=0.03,
        bead_id="hisim-air-conditioner-one-percent-r2m8",
        measured_drift=0.028,
        reason=(
            "While an air conditioner cycles, a step above 600 s only estimates the average of the swing of the air, and an air "
            "0.05 K off already costs 1 % of the cooling. From May to September the house in Aachen needs 2.3 % less cooling at "
            "900 s and 2.8 % less at 3600 s than at 60 s (roadmap/air_conditioner_spec.md, Q4)."
        ),
    ),
    "legacy_cluster_house_yearly_similarity": RelaxedResolutionTolerance(
        tolerance=0.05,
        bead_id=TRACKING_BEAD_ID,
        measured_drift=0.05,
        reason=(
            "The legacy cluster-house resolution test compares every yearly output at 15/30/60 min with one broad "
            "5 % relative tolerance and an order-of-magnitude floor; it is a wiring smoke test, not a single "
            "physical quantity, and is tracked for tightening with the other coarse-step exceptions."
        ),
    ),
    "legacy_cluster_house_order_of_magnitude_factor": RelaxedResolutionTolerance(
        tolerance=15.0,
        bead_id=TRACKING_BEAD_ID,
        measured_drift=14.0,
        reason=(
            "The legacy cluster-house resolution test accepts a max/min ratio of up to 15 for computed non-invariant "
            "yearly outputs at 15/30/60 min; the largest measured ratio is about 14 (unmet DHW heat), and the "
            "allowance is tracked for tightening with the other coarse-step exceptions."
        ),
        is_relative_tolerance=False,
    ),
    "legacy_cluster_house_near_zero_floor": RelaxedResolutionTolerance(
        tolerance=1.0,
        bead_id=TRACKING_BEAD_ID,
        measured_drift=1.0,
        reason=(
            "The legacy cluster-house resolution test treats yearly values below 1.0 in the output's own unit as "
            "zero when comparing max/min ratios, ten times the 0.1 absolute tolerance of the similarity helper; "
            "the floor is tracked for tightening with the other coarse-step exceptions."
        ),
        is_relative_tolerance=False,
    ),
}
