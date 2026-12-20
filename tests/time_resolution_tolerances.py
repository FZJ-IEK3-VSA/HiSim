"""The tolerances of the time-resolution tests against the 60 s reference.

``system_docs/modelling_guide.md`` §3 sets 60 s as the reference and 1 % as the default agreement of a
coarse-step model on energy figures. Every wider tolerance the time-resolution tests assert is registered here as a
:class:`RelaxedResolutionTolerance` naming its tracking bead, the measured drift and why the drift is accepted; tests
import :data:`COARSE_STEP_ENERGY_RELATIVE_TOLERANCE` or the registered entry instead of spelling a literal tolerance
of their own. This includes the cooling week's 6 % bound and the legacy cluster-house similarity factor and floor.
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
        tolerance=0.85,
        bead_id="hisim-component-physics-4g9.142",
        measured_drift=0.8049,
        reason=(
            "After #1493 (Option A 7.5 kWh home battery sizing), the floor-heated heat-pump twin's heating-season "
            "underheating hours at 60 s stay flat at 14.27 h (vs 14.23 h before), while 900 s jumps from 15.75 h to "
            "25.75 h (+11.48 h, +80.49 %) across ~20 cold sunny winter midday episodes where EMS PV mode's +5 K DHW "
            "raise triggers a 900 s-quantized DHW charge that starves space heating. Tracked in "
            "hisim-component-physics-4g9.142 (owner decision 2026-12-20) to isolate and fix the 900 s PV-raised DHW "
            "starvation and tighten this bound back down."
        ),
    ),
    "dhw_tap_heat_3600s": RelaxedResolutionTolerance(
        tolerance=0.015,
        bead_id=TRACKING_BEAD_ID,
        measured_drift=0.0101,
        reason=(
            "Owner decision of 2026-12-20 (#1493): with realistic 7.5 kWh battery sizing triggering more winter "
            "PV-mode DHW raises, household_heatpump_building_sizer's four-week January tap heat at 3600 s measures "
            "235.22 kWh against 237.62 kWh at 60 s (-1.0086 %, 0.0086 % past the 1 % baseline). Matches the 1.5 % "
            "3600 s generator-heat exception right below; 900 s stays at the strict 1 % baseline."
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
    "heat_pump_starts_and_start_up_loss_900s": RelaxedResolutionTolerance(
        tolerance=0.25,
        bead_id=TRACKING_BEAD_ID,
        measured_drift=0.1042,
        reason=(
            "Owner decisions of 2026-11-26 (roadmap/heat_pump_modulation_spec.md D13): the yearly starts are an "
            "order-of-magnitude figure, so the 900 s hysteresis-cycle estimate and the start-up loss that follows "
            "the starts are held to within 25 % of the 60 s count; the full-year golden space-heating starts "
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
    "cooling_building_heat_900s": RelaxedResolutionTolerance(
        tolerance=0.06,
        bead_id=TRACKING_BEAD_ID,
        measured_drift=0.0519,
        reason=(
            "The July cooling week of the heat-pump twin delivers +5.19 % more cooling to the building at 900 s "
            "than at 60 s (76.089 vs 80.035 kWh) with the constant nominal secondary flow: the 60 s run crosses the "
            "20 °C switch-off and opens windows across its 5 K hysteresis band while 900 s part-load holds 20 °C. "
            "The 3600 s divergence (-26.2 %) remains tracked in bead hisim-cooling-step-length-27a7."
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
