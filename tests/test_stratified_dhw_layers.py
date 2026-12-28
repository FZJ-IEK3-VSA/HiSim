"""Unit tests T1 to T8 of the pure sub-stepped stratified DHW layer solver.

Covers the properties of ``hisim.components.stratified_dhw_storage.layers`` that §6 of
``roadmap/stratified_water_storage_spec.md`` lists for the solver:

* T1 — energy closure per step over random profiles (including inverted), N in {2, 5, 10, 20}, dt in {60, 900, 3600} s,
       and no layer ends outside the range of the temperatures that were mixed
* T2 — pure transport (plug flow, half-layer step, §4.3 60 s & 900 s worked steps, single-layer coil)
* T3 — pure conduction (two-layer step, first-order convergence to exact exponential, build stability refusal)
* T4 — tap draw (above T_warm, below T_warm unmet share, at/below T_cold, 3600 s draw emptying top layer)
* T5 — buoyancy inversion merge (pairwise, fully inverted, energy conservation, monotone untouched, plume heating)
* T6 — same standby loss and total UA as the mixed node
* T7 — combined sub-step rule (flow-free, 60 s floor, Courant guard of coils and tap, running maximum, one step
       worked out by hand, step-length invariance)
* T8 — build-time refusals (N < 2 / non-int, heights outside [0, 1], inverted coil, step length, tap and mains
       temperatures, volume and coefficients, conduction stability at dt, and no refusal for large flows or coarse steps)
"""

import dataclasses
import math
import random
from typing import Any, Dict, List, Tuple, Type

import pytest

from hisim import hydronics
from hisim.components.simple_water_storage import SimpleWaterStorage
from hisim.components.stratified_dhw_storage.layers import (
    CoilPorts,
    ConductionStabilityError,
    InvalidNumberOfLayersError,
    InvertedCoilPortsError,
    LayerStep,
    PortHeightOutOfRangeError,
    StratifiedLayers,
    StratifiedTankConfigError,
)
from hisim.hydronics import (
    HydronicsError,
    Inflow,
    MixedNode,
    NegativeDemandError,
    NegativeHeatLossCoefficientError,
    NegativeMassFlowError,
    NonPositiveHeatCapacityError,
    NonPositiveTimestepError,
    ValveTemperatureOrderError,
)

pytestmark = pytest.mark.base

DEFAULT_VOLUME_L = 250.0
DEFAULT_U_W_PER_M2_K = 0.36
DEFAULT_LAMBDA_W_PER_M_K = 1.0
DEFAULT_TAP_C = 40.0
DEFAULT_MAINS_C = 10.0
DEFAULT_COIL_HEIGHTS: Tuple[Tuple[float, float], ...] = ((1.0, 0.5), (0.25, 0.0))


def make_preset_tank(
    *,
    number_of_layers: int = 10,
    dt_s: float = 900.0,
    volume_in_liter: float = DEFAULT_VOLUME_L,
    u_w_per_m2_k: float = DEFAULT_U_W_PER_M2_K,
    lambda_w_per_m_k: float = DEFAULT_LAMBDA_W_PER_M_K,
    coil_height_fractions: Tuple[Tuple[float, float], ...] = DEFAULT_COIL_HEIGHTS,
) -> StratifiedLayers:
    """Build a preset-geometry stratified tank with configurable overrides for tests."""
    return StratifiedLayers.from_tank_geometry(
        volume_in_liter=volume_in_liter,
        number_of_layers=number_of_layers,
        heat_transfer_coefficient_w_per_m2_k=u_w_per_m2_k,
        effective_vertical_conductivity_w_per_m_k=lambda_w_per_m_k,
        coil_height_fractions=coil_height_fractions,
        tap_temperature_c=DEFAULT_TAP_C,
        mains_water_temperature_c=DEFAULT_MAINS_C,
        dt_s=dt_s,
    )


def substeps_for(
    tank: StratifiedLayers,
    coil_flows_kg_per_s: Tuple[float, ...],
    demand_kg_per_s: float,
    largest_earlier_number_of_substeps: int = 1,
) -> int:
    """Return the sub-step count the tank uses for these flows, as :meth:`StratifiedLayers.step` works it out."""
    return tank.number_of_substeps(
        max_courant_number=tank.max_courant_number(
            coil_flows_kg_per_s=coil_flows_kg_per_s, demand_kg_per_s=demand_kg_per_s
        ),
        largest_earlier_number_of_substeps=largest_earlier_number_of_substeps,
    )


def energy_balance_residual_j(result: LayerStep) -> float:
    """Return ``ΔU - (Σ coils - tap - loss)``, in J."""
    net_in_j = math.fsum((*result.coil_heat_j_per_coil, -result.tap_heat_j, -result.loss_j))
    return result.stored_energy_change_j - net_in_j


def assert_energy_closes(tank: StratifiedLayers, t0: Tuple[float, ...], result: LayerStep) -> None:
    """Assert energy closure to float64 precision (well below 1e-10 Wh and 1e-12 of energy scale)."""
    residual = abs(energy_balance_residual_j(result))
    throughput = math.fsum(
        abs(v)
        for v in (*result.coil_heat_j_per_coil, result.tap_heat_j, result.loss_j, result.stored_energy_change_j)
    )
    t_scale = max(1.0, *(abs(t) for t in (*t0, *result.t_end_c_per_layer)))
    internal_energy_scale = tank.number_of_layers * tank.layer_heat_capacity_j_per_k * t_scale
    # Float64 rounding of T_k + dT_k over n sub-steps leaves up to O(n * C_total * ulp(T_scale)) J; the largest residual of T1 is 1.1e-7 J (3e-11 Wh).
    bound_j = max(1e-9, 1e-12 * (internal_energy_scale + throughput))
    assert residual <= bound_j, (
        f"Residual {residual:.3e} J ({residual / 3600.0:.3e} Wh) exceeds bound {bound_j:.3e} J "
        f"(N={tank.number_of_layers}, dt={tank.dt_s}, n={result.number_of_substeps})"
    )
    assert residual / 3600.0 < 1e-10, f"Residual {residual / 3600.0:.3e} Wh exceeds 1e-10 Wh"


# --- T1: Energy closure per step -----------------------------------------------------------------------------


@pytest.mark.parametrize("number_of_layers", [2, 5, 10, 20])
@pytest.mark.parametrize("dt_s", [60.0, 900.0, 3600.0])
def test_t1_energy_closure_per_step(number_of_layers: int, dt_s: float) -> None:
    """T1: random profiles (including inverted), flows, supplies and draws close energy to float precision."""
    rng = random.Random(1000 * number_of_layers + int(dt_s))
    tank = make_preset_tank(number_of_layers=number_of_layers, dt_s=dt_s)
    floor_n = math.ceil(dt_s / StratifiedLayers.LONGEST_SUBSTEP_IN_SECONDS)

    for case_idx in range(36):
        # Mix monotone and deliberately inverted profiles so buoyancy_merge is exercised.
        if case_idx % 2 == 0:
            t0 = tuple(sorted(rng.uniform(5.0, 80.0) for _ in range(number_of_layers)))
        else:
            t0 = tuple(rng.uniform(5.0, 80.0) for _ in range(number_of_layers))

        flow_free = case_idx % 3 == 0
        if flow_free:
            streams = (Inflow(0.0, rng.uniform(20.0, 80.0)), Inflow(0.0, rng.uniform(20.0, 80.0)))
            demand = 0.0
        else:
            primary_flow = 0.0 if rng.random() < 0.25 else rng.uniform(0.01, 0.5)
            secondary_flow = 0.0 if rng.random() < 0.25 else rng.uniform(0.005, 0.2)
            demand = 0.0 if rng.random() < 0.25 else rng.uniform(0.005, 0.2)
            if primary_flow == 0.0 and secondary_flow == 0.0 and demand == 0.0:
                demand = 0.05
            streams = (
                Inflow(primary_flow, rng.uniform(45.0, 80.0)),
                Inflow(secondary_flow, rng.uniform(20.0, 85.0)),
            )

        t_amb = rng.uniform(-5.0, 30.0)
        n_max = rng.choice([1, 1, 5, 25])
        result = tank.step(
            t0_c_per_layer=t0,
            coil_streams=streams,
            demand_kg_per_s=demand,
            t_amb_c=t_amb,
            largest_earlier_number_of_substeps=n_max,
        )

        assert_energy_closes(tank, t0, result)

        # Each coil's heat is what its generator books from the published flow, supply and return, with 4180 J/(kg K).
        for stream, t_ret, heat_j in zip(
            streams, result.coil_return_c_per_coil, result.coil_heat_j_per_coil, strict=True
        ):
            expected_heat_j = stream.mass_flow_kg_per_s * 4180.0 * (stream.temperature_c - t_ret) * dt_s
            assert heat_j == pytest.approx(expected_heat_j, rel=1e-12, abs=1e-9)

        # End profile is always monotone non-decreasing after buoyancy merge.
        assert all(
            low <= high for low, high in zip(result.t_end_c_per_layer, result.t_end_c_per_layer[1:], strict=False)
        )

        # Mixing never leaves the range of what is mixed: the start profile, the flowing streams, the surroundings.
        mixed_c = [*t0, t_amb, *(stream.temperature_c for stream in streams if stream.mass_flow_kg_per_s > 0.0)]
        if demand > 0.0:
            mixed_c.append(DEFAULT_MAINS_C)
        assert min(mixed_c) - 1e-9 <= result.t_end_c_per_layer[0]
        assert result.t_end_c_per_layer[-1] <= max(mixed_c) + 1e-9

        # Combined rule check.
        if flow_free:
            assert result.number_of_substeps == 1
            assert result.max_courant_number == 0.0
        else:
            assert result.number_of_substeps >= max(floor_n, n_max, math.ceil(result.max_courant_number))


# --- T2: Pure transport --------------------------------------------------------------------------------------


def test_t2_plug_flow_shifts_by_one_layer_per_substep() -> None:
    """T2: with no conduction and no loss, one layer mass per sub-step shifts the profile by exactly one layer."""
    tank = make_preset_tank(
        number_of_layers=5,
        dt_s=60.0,
        u_w_per_m2_k=0.0,
        lambda_w_per_m_k=0.0,
        coil_height_fractions=((1.0, 0.0),),
    )
    m_one_layer_per_step = tank.layer_mass_kg / 60.0
    t0 = (20.0, 30.0, 40.0, 50.0, 60.0)
    result = tank.step(
        t0_c_per_layer=t0,
        coil_streams=(Inflow(m_one_layer_per_step, 70.0),),
        demand_kg_per_s=0.0,
        t_amb_c=20.0,
    )
    assert result.number_of_substeps == 1
    assert result.t_end_c_per_layer == pytest.approx((30.0, 40.0, 50.0, 60.0, 70.0), abs=1e-12)
    assert result.coil_return_c_per_coil == (20.0,)


def test_t2_half_layer_mass_ends_at_mean_of_self_and_upstream() -> None:
    """T2: half a layer mass per sub-step leaves each entering layer at the exact mean of itself and upstream."""
    tank = make_preset_tank(
        number_of_layers=4,
        dt_s=60.0,
        u_w_per_m2_k=0.0,
        lambda_w_per_m_k=0.0,
        coil_height_fractions=((1.0, 0.0),),
    )
    m_half_layer = 0.5 * tank.layer_mass_kg / 60.0
    t0 = (20.0, 30.0, 40.0, 50.0)
    result = tank.step(
        t0_c_per_layer=t0,
        coil_streams=(Inflow(m_half_layer, 70.0),),
        demand_kg_per_s=0.0,
        t_amb_c=20.0,
    )
    assert result.number_of_substeps == 1
    assert result.t_end_c_per_layer == pytest.approx((25.0, 35.0, 45.0, 60.0), abs=1e-12)


def test_t2_worked_steps_from_spec_section_4_3() -> None:
    """T2: §4.3 worked example at 60 s (n=1) and 900 s (n=15) reproduces every published figure."""
    t0 = (20.0, 20.0, 50.0, 55.0, 58.0)
    hp_stream = (Inflow(0.369, 63.0),)

    # 60 s worked step
    tank_60 = make_preset_tank(
        number_of_layers=5,
        dt_s=60.0,
        u_w_per_m2_k=0.0,
        lambda_w_per_m_k=0.0,
        coil_height_fractions=((1.0, 0.5),),
    )
    res_60 = tank_60.step(t0_c_per_layer=t0, coil_streams=hp_stream, demand_kg_per_s=0.0, t_amb_c=20.0)
    assert res_60.number_of_substeps == 1
    assert res_60.t_end_c_per_layer == pytest.approx((20.0, 20.0, 52.23, 56.34, 60.23), abs=0.01)
    assert res_60.coil_return_c_per_coil == pytest.approx((50.0,), abs=1e-12)
    assert res_60.coil_heat_j_per_coil[0] / 1e3 == pytest.approx(1203.09, abs=0.1)

    # 900 s worked step
    tank_900 = make_preset_tank(
        number_of_layers=5,
        dt_s=900.0,
        u_w_per_m2_k=0.0,
        lambda_w_per_m_k=0.0,
        coil_height_fractions=((1.0, 0.5),),
    )
    res_900 = tank_900.step(t0_c_per_layer=t0, coil_streams=hp_stream, demand_kg_per_s=0.0, t_amb_c=20.0)
    assert res_900.number_of_substeps == 15
    assert res_900.t_end_c_per_layer == pytest.approx((20.0, 20.0, 62.94, 62.99, 63.00), abs=0.01)
    assert res_900.coil_return_c_per_coil[0] == pytest.approx(59.13, abs=0.01)
    assert res_900.coil_heat_j_per_coil[0] / 1e3 == pytest.approx(5375.0, abs=1.0)
    assert_energy_closes(tank_900, t0, res_900)


def test_t2_same_layer_coil_moves_no_through_flow_and_matches_mixed_node_as_a_to_zero() -> None:
    """T2: a coil with inlet == outlet generates zero through-flow and matches MixedNode for small a."""
    # At N = 5, layer 3's centre is h = 0.5 -> single-layer weight ((3, 1.0),).
    tank = make_preset_tank(
        number_of_layers=5,
        dt_s=60.0,
        u_w_per_m2_k=0.0,
        lambda_w_per_m_k=0.0,
        coil_height_fractions=((0.5, 0.5),),
    )
    assert tank.coil_ports == (CoilPorts(inlet_weights=((3, 1.0),), outlet_weights=((3, 1.0),)),)
    assert StratifiedLayers.through_flows(
        number_of_layers=5,
        coil_ports=tank.coil_ports,
        coil_flows_kg_per_s=(0.001,),
        tap_draw_kg_per_s=0.0,
    ) == (0.0, 0.0, 0.0, 0.0)

    t0 = (20.0, 30.0, 40.0, 60.0, 70.0)
    tiny_flow = 1e-4  # a = m*dt/M_k ~ 1.2e-4
    res = tank.step(t0_c_per_layer=t0, coil_streams=(Inflow(tiny_flow, 50.0),), demand_kg_per_s=0.0, t_amb_c=20.0)
    mixed = MixedNode.step(
        t0_c=40.0,
        inflows=(Inflow(tiny_flow, 50.0),),
        ua_w_per_k=0.0,
        t_amb_c=20.0,
        dt_s=60.0,
        heat_capacity_j_per_k=tank.layer_heat_capacity_j_per_k,
    )
    assert res.t_end_c_per_layer[0] == 20.0
    assert res.t_end_c_per_layer[1] == 30.0
    assert res.t_end_c_per_layer[3] == 60.0
    assert res.t_end_c_per_layer[4] == 70.0
    assert res.t_end_c_per_layer[2] == pytest.approx(mixed.t_end_c, abs=1e-6)

    # Fractional same-height coil (h = 0.55 at N = 5 -> ((3, 0.75), (4, 0.25))): zero through-flow & exact closure.
    tank_frac = make_preset_tank(
        number_of_layers=5,
        dt_s=60.0,
        u_w_per_m2_k=0.0,
        lambda_w_per_m_k=0.0,
        coil_height_fractions=((0.55, 0.55),),
    )
    assert StratifiedLayers.through_flows(
        number_of_layers=5,
        coil_ports=tank_frac.coil_ports,
        coil_flows_kg_per_s=(0.05,),
        tap_draw_kg_per_s=0.0,
    ) == (0.0, 0.0, 0.0, 0.0)
    res_frac = tank_frac.step(t0_c_per_layer=t0, coil_streams=(Inflow(0.05, 55.0),), demand_kg_per_s=0.0, t_amb_c=20.0)
    assert res_frac.t_end_c_per_layer[0] == 20.0
    assert res_frac.t_end_c_per_layer[1] == 30.0
    assert res_frac.t_end_c_per_layer[4] == 70.0
    assert res_frac.coil_return_c_per_coil[0] == pytest.approx(0.75 * 40.0 + 0.25 * 60.0, abs=1e-12)
    assert_energy_closes(tank_frac, t0, res_frac)


# --- T3: Pure conduction -------------------------------------------------------------------------------------


def test_t3_pure_conduction_moves_expected_heat_and_converges_first_order() -> None:
    """T3: two layers at 20 and 60 °C move UA_cond * 40 * dt per step and match exact exponential to O(dt)."""
    tank_1 = make_preset_tank(number_of_layers=2, dt_s=60.0, u_w_per_m2_k=0.0, lambda_w_per_m_k=5.0)
    res_1 = tank_1.step(
        t0_c_per_layer=(20.0, 60.0),
        coil_streams=(Inflow(0.0, 0.0), Inflow(0.0, 0.0)),
        demand_kg_per_s=0.0,
        t_amb_c=20.0,
    )
    assert res_1.number_of_substeps == 1
    # lambda A / (H / 2) of the 250 l cylinder: R = (0.25 / 4 pi)^(1/3) = 0.27096 m, A = 0.23065 m2, H = 1.08385 m.
    assert tank_1.interlayer_conductance_w_per_k == pytest.approx(5.0 * 0.23065 / (1.08385 / 2.0), rel=1e-4)
    assert tank_1.layer_heat_capacity_j_per_k == pytest.approx(124.0 * 4180.0, rel=1e-12)
    expected_heat_j = tank_1.interlayer_conductance_w_per_k * 40.0 * 60.0
    delta_t = expected_heat_j / tank_1.layer_heat_capacity_j_per_k
    assert res_1.t_end_c_per_layer == pytest.approx((20.0 + delta_t, 60.0 - delta_t), abs=1e-13)
    assert_energy_closes(tank_1, (20.0, 60.0), res_1)

    # Compare explicit stepping over T = 36000 s against exact analytical decay at two step sizes (dt and dt/2).
    total_time_s = 36000.0
    errors: List[float] = []
    for dt_s in (600.0, 300.0):
        tank = make_preset_tank(number_of_layers=2, dt_s=dt_s, u_w_per_m2_k=0.0, lambda_w_per_m_k=20.0)
        temps: Tuple[float, ...] = (20.0, 60.0)
        n_steps = int(total_time_s // dt_s)
        for _ in range(n_steps):
            temps = tank.step(
                t0_c_per_layer=temps,
                coil_streams=(Inflow(0.0, 0.0), Inflow(0.0, 0.0)),
                demand_kg_per_s=0.0,
                t_amb_c=20.0,
            ).t_end_c_per_layer
        exact_diff = 40.0 * math.exp(-2.0 * tank.interlayer_conductance_w_per_k * total_time_s / tank.layer_heat_capacity_j_per_k)
        actual_diff = temps[1] - temps[0]
        errors.append(abs(actual_diff - exact_diff))

    # First-order accuracy: halving dt approximately halves the error.
    assert errors[1] < errors[0] * 0.55


# --- T4: Tap draw --------------------------------------------------------------------------------------------


def test_t4_tap_draw_above_below_and_at_cold_plus_top_layer_depletion() -> None:
    """T4: tap draw heat, cold-front advance, unmet share below 40 °C, zero below 10 °C, and 3600 s depletion."""
    tank_60 = make_preset_tank(
        number_of_layers=5,
        dt_s=60.0,
        u_w_per_m2_k=0.0,
        lambda_w_per_m_k=0.0,
        coil_height_fractions=((1.0, 0.5),),
    )
    demand = 0.15  # kg/s at 40 °C
    t0 = (20.0, 20.0, 60.0, 60.0, 60.0)
    res = tank_60.step(t0_c_per_layer=t0, coil_streams=(Inflow(0.0, 0.0),), demand_kg_per_s=demand, t_amb_c=20.0)

    expected_m_hot = demand * (40.0 - 10.0) / (60.0 - 10.0)
    expected_demand_heat_j = demand * 4180.0 * (40.0 - 10.0) * 60.0
    assert res.tap_hot_water_kg_per_s == pytest.approx(expected_m_hot, rel=1e-12)
    assert res.tap_heat_j == pytest.approx(expected_demand_heat_j, rel=1e-12)
    assert res.tap_unmet_fraction == 0.0
    assert res.tap_unmet_heat_j == 0.0
    # Cold front at boundary 2/3 advances upward by m_hot * dt / M_k layers.
    shift_fraction = expected_m_hot * 60.0 / tank_60.layer_mass_kg
    assert res.t_end_c_per_layer[2] == pytest.approx(60.0 - shift_fraction * (60.0 - 20.0), abs=1e-12)
    assert res.t_end_c_per_layer[0] == pytest.approx(20.0 - shift_fraction * (20.0 - 10.0), abs=1e-12)

    # Top layer below 40 °C (25 °C): all of m_d passes unmixed, unmet share is (40 - 25) / (40 - 10) = 0.5.
    res_luke = tank_60.step(
        t0_c_per_layer=(15.0, 15.0, 20.0, 25.0, 25.0),
        coil_streams=(Inflow(0.0, 0.0),),
        demand_kg_per_s=demand,
        t_amb_c=20.0,
    )
    assert res_luke.tap_hot_water_kg_per_s == pytest.approx(demand, rel=1e-12)
    assert res_luke.tap_unmet_fraction == pytest.approx((40.0 - 25.0) / (40.0 - 10.0), rel=1e-12)
    assert res_luke.tap_heat_j + res_luke.tap_unmet_heat_j == pytest.approx(expected_demand_heat_j, rel=1e-12)

    # Top layer at or below 10 °C: nothing drawn, 100 % unmet.
    for cold_top in (10.0, 5.0):
        res_cold = tank_60.step(
            t0_c_per_layer=(cold_top,) * 5,
            coil_streams=(Inflow(0.0, 0.0),),
            demand_kg_per_s=demand,
            t_amb_c=20.0,
        )
        assert res_cold.tap_hot_water_kg_per_s == 0.0
        assert res_cold.tap_heat_j == 0.0
        assert res_cold.tap_unmet_fraction == 1.0
        assert res_cold.tap_unmet_heat_j == pytest.approx(expected_demand_heat_j, rel=1e-12)

    # 3600 s step where draw empties the hot top layer: later sub-steps draw from the cooler rising column.
    tank_3600 = make_preset_tank(
        number_of_layers=5,
        dt_s=3600.0,
        u_w_per_m2_k=0.0,
        lambda_w_per_m_k=0.0,
        coil_height_fractions=((1.0, 0.5),),
    )
    res_long = tank_3600.step(
        t0_c_per_layer=(15.0, 15.0, 15.0, 25.0, 60.0),
        coil_streams=(Inflow(0.0, 0.0),),
        demand_kg_per_s=0.05,
        t_amb_c=20.0,
    )
    assert res_long.number_of_substeps == 60
    assert res_long.tap_unmet_fraction > 0.0
    assert res_long.tap_unmet_heat_j > 0.0
    demand_3600_j = hydronics.circuit_power_w(mass_flow_kg_per_s=0.05, t_supply_c=40.0, t_return_c=10.0) * 3600.0
    assert res_long.tap_heat_j + res_long.tap_unmet_heat_j == pytest.approx(demand_3600_j, rel=1e-12)
    assert_energy_closes(tank_3600, (15.0, 15.0, 15.0, 25.0, 60.0), res_long)
    # 60 consecutive 60 s steps give the same layers, the same delivered and unmet heat and the same mean draw.
    temps: Tuple[float, ...] = (15.0, 15.0, 15.0, 25.0, 60.0)
    sum_tap_j = 0.0
    sum_unmet_j = 0.0
    sum_hot_water_kg_per_s = 0.0
    for _ in range(60):
        step_i = tank_60.step(t0_c_per_layer=temps, coil_streams=(Inflow(0.0, 0.0),), demand_kg_per_s=0.05, t_amb_c=20.0)
        temps = step_i.t_end_c_per_layer
        sum_tap_j += step_i.tap_heat_j
        sum_unmet_j += step_i.tap_unmet_heat_j
        sum_hot_water_kg_per_s += step_i.tap_hot_water_kg_per_s
    assert res_long.t_end_c_per_layer == pytest.approx(temps, abs=1e-12)
    assert res_long.tap_heat_j == pytest.approx(sum_tap_j, rel=1e-13)
    assert res_long.tap_unmet_heat_j == pytest.approx(sum_unmet_j, rel=1e-13)
    assert res_long.tap_hot_water_kg_per_s == pytest.approx(sum_hot_water_kg_per_s / 60.0, rel=1e-13)


# --- T5: Buoyancy merge --------------------------------------------------------------------------------------


def test_t5_buoyancy_merge_properties_and_solar_plume() -> None:
    """T5: inverted layers merge to mean, fully inverted becomes uniform, sum preserved, monotone untouched."""
    # Bottom warmer than next merges pairwise.
    assert StratifiedLayers.buoyancy_merge((60.0, 40.0, 70.0)) == (50.0, 50.0, 70.0)
    # Cascade across multiple neighbours.
    assert StratifiedLayers.buoyancy_merge((60.0, 40.0, 45.0)) == pytest.approx(
        (48.333333333333336,) * 3, abs=1e-13
    )
    # Fully inverted profile collapses to the exact uniform mean.
    inverted = (80.0, 60.0, 45.0, 30.0, 15.0)
    expected_mean = math.fsum(inverted) / len(inverted)
    assert StratifiedLayers.buoyancy_merge(inverted) == pytest.approx((expected_mean,) * 5, abs=1e-13)
    # Monotone profile is returned bit-for-bit untouched.
    monotone = (10.1, 20.2, 20.2, 45.7, 63.9)
    assert StratifiedLayers.buoyancy_merge(monotone) == monotone

    # Energy sum is preserved across random profiles.
    rng = random.Random(505)
    for _ in range(200):
        profile = tuple(rng.uniform(5.0, 90.0) for _ in range(rng.randint(2, 20)))
        merged = StratifiedLayers.buoyancy_merge(profile)
        assert all(a <= b for a, b in zip(merged, merged[1:], strict=False))
        assert math.fsum(merged) == pytest.approx(math.fsum(profile), rel=1e-14, abs=1e-12)

    # Bottom solar coil heating a uniform tank lifts lower layers together without inversion.
    tank = make_preset_tank(number_of_layers=5, dt_s=60.0, u_w_per_m2_k=0.0, lambda_w_per_m_k=0.0)
    res = tank.step(
        t0_c_per_layer=(20.0, 20.0, 20.0, 20.0, 20.0),
        coil_streams=(Inflow(0.0, 0.0), Inflow(0.05, 70.0)),
        demand_kg_per_s=0.0,
        t_amb_c=20.0,
    )
    assert all(a <= b for a, b in zip(res.t_end_c_per_layer, res.t_end_c_per_layer[1:], strict=False))
    # Solar coil enters layer 2 (index 1) and leaves layer 1 (index 0): heated layer 2 rises through layers 3..5.
    assert res.t_end_c_per_layer[1] == pytest.approx(res.t_end_c_per_layer[4], abs=1e-12)
    assert res.t_end_c_per_layer[4] > 20.0
    assert_energy_closes(tank, (20.0, 20.0, 20.0, 20.0, 20.0), res)


# --- T6: Same standby loss as MixedNode ----------------------------------------------------------------------


def test_t6_uniform_tank_standby_loss_and_total_ua_match_mixed_node() -> None:
    """T6: Σ UA_k equals SimpleWaterStorage's UA and standby loss matches MixedNode within O(a)."""
    storage_helper = object.__new__(SimpleWaterStorage)
    for n_layers in (2, 5, 10, 20):
        tank = make_preset_tank(number_of_layers=n_layers, dt_s=900.0)
        expected_surface_m2 = storage_helper.calculate_surface_area_of_storage(DEFAULT_VOLUME_L)
        expected_ua_w_per_k = DEFAULT_U_W_PER_M2_K * expected_surface_m2
        assert math.fsum(tank.layer_loss_coefficients_w_per_k) == pytest.approx(expected_ua_w_per_k, rel=1e-14)

        total_c_j_per_k = tank.layer_heat_capacity_j_per_k * n_layers
        res_layers = tank.step(
            t0_c_per_layer=(60.0,) * n_layers,
            coil_streams=(Inflow(0.0, 0.0), Inflow(0.0, 0.0)),
            demand_kg_per_s=0.0,
            t_amb_c=15.0,
        )
        res_mixed = MixedNode.step(
            t0_c=60.0,
            inflows=(),
            ua_w_per_k=expected_ua_w_per_k,
            t_amb_c=15.0,
            dt_s=900.0,
            heat_capacity_j_per_k=total_c_j_per_k,
        )
        a_exp = expected_ua_w_per_k * 900.0 / total_c_j_per_k
        rel_diff = abs(res_layers.loss_j - res_mixed.loss_j) / res_mixed.loss_j
        # Explicit start-of-step loss differs from MixedNode's step-mean loss by ~(a / 2).
        assert rel_diff <= a_exp
        assert rel_diff == pytest.approx(0.5 * a_exp, rel=0.05)


# --- T7: Combined sub-step rule ------------------------------------------------------------------------------


def test_t7_combined_rule_substep_counts() -> None:
    """T7: flow-free n=1, 60 s floor, Courant guard and running maximum."""
    # Flow-free passes always take n=1 even with an earlier n_max=40.
    for dt_s in (900.0, 3600.0):
        tank = make_preset_tank(number_of_layers=10, dt_s=dt_s)
        res = tank.step(
            t0_c_per_layer=tuple(20.0 + 4.0 * i for i in range(10)),
            coil_streams=(Inflow(0.0, 70.0), Inflow(0.0, 50.0)),
            demand_kg_per_s=0.0,
            t_amb_c=18.0,
            largest_earlier_number_of_substeps=40,
        )
        assert res.number_of_substeps == 1
        assert (res.tap_hot_water_kg_per_s, res.tap_heat_j, res.tap_unmet_fraction, res.tap_unmet_heat_j) == (0.0, 0.0, 0.0, 0.0)
        assert_energy_closes(tank, tuple(20.0 + 4.0 * i for i in range(10)), res)

    # Floor of 15 at 900 s for trickle flow (1e-6 kg/s) and tap draw alone; floor of 60 at 3600 s.
    tank_900 = make_preset_tank(number_of_layers=10, dt_s=900.0)
    assert substeps_for(tank_900, (1e-6, 0.0), 0.0) == 15
    assert substeps_for(tank_900, (0.0, 0.0), 0.05) == 15
    tank_3600 = make_preset_tank(number_of_layers=10, dt_s=3600.0)
    assert substeps_for(tank_3600, (1e-6, 0.0), 0.0) == 60

    # Guard above the floor: 1.0 kg/s at 900 s with M_k = 49.6 kg (1000 l, N = 20) -> Co = 18.145 -> n = 19.
    tank_guard = make_preset_tank(volume_in_liter=1000.0, number_of_layers=20, dt_s=900.0)
    assert tank_guard.layer_mass_kg == pytest.approx(49.6, rel=1e-12)
    co = tank_guard.max_courant_number(coil_flows_kg_per_s=(1.0, 0.0), demand_kg_per_s=0.0)
    assert co == pytest.approx(900.0 / 49.6, rel=1e-12)
    assert substeps_for(tank_guard, (1.0, 0.0), 0.0) == 19
    assert substeps_for(tank_guard, (1.0, 0.0), 0.0, 25) == 25
    assert substeps_for(tank_guard, (0.1, 0.0), 0.0, 19) == 19

    # At 60 s and N=10 (M_k = 24.8 kg): 0.369 kg/s gives Co = 0.89 -> n=1; 0.59 kg/s gives Co = 1.43 -> n=2.
    tank_60 = make_preset_tank(number_of_layers=10, dt_s=60.0)
    assert substeps_for(tank_60, (0.369, 0.0), 0.0) == 1
    assert substeps_for(tank_60, (0.59, 0.0), 0.0) == 2

    # A tap draw alone: 1.0 kg/s in 60 s is 60 kg, 2.42 of these layers.
    assert substeps_for(tank_60, (0.0, 0.0), 1.0) == 3


def test_t7_large_tap_draw_keeps_the_tank_above_the_mains_temperature() -> None:
    """T7: a tap draw of more than one layer per minute raises n, so the refill never cools a layer below 10 °C."""
    tank = make_preset_tank(number_of_layers=20, dt_s=3600.0)
    result = tank.step(
        t0_c_per_layer=(60.0,) * 20,
        coil_streams=(Inflow(0.0, 0.0), Inflow(0.0, 0.0)),
        demand_kg_per_s=0.3,
        t_amb_c=20.0,
    )
    # 0.3 kg/s for 3600 s is 1080 kg, 87.1 layers of 12.4 kg.
    assert result.max_courant_number == pytest.approx(1080.0 / 12.4, rel=1e-12)
    assert result.number_of_substeps == 88
    assert result.t_end_c_per_layer[0] >= 10.0
    # The tank holds 248 kg at 60 °C, so at most 248 * 50 of the 1080 * 30 kg K asked for can be delivered.
    assert result.tap_unmet_fraction > 1.0 - 248.0 * 50.0 / (1080.0 * 30.0)


def test_t7_one_step_worked_out_by_hand_with_coil_tap_conduction_and_loss() -> None:
    """T7: a two-layer step with every term at once equals the balance written out term by term, and is one balance and one merge."""
    tank = make_preset_tank(number_of_layers=2, dt_s=60.0, coil_height_fractions=((1.0, 0.0),))
    bottom_c, top_c, supply_c, surrounding_c = 30.0, 50.0, 65.0, 18.0
    coil_kg_per_s, demand_kg_per_s = 0.2, 0.06
    result = tank.step(
        t0_c_per_layer=(bottom_c, top_c),
        coil_streams=(Inflow(coil_kg_per_s, supply_c),),
        demand_kg_per_s=demand_kg_per_s,
        t_amb_c=surrounding_c,
    )
    assert result.number_of_substeps == 1
    hot_kg_per_s = demand_kg_per_s * 30.0 / 40.0  # 40 °C out of 50 °C water and 10 °C mains water
    down_kg_per_s = coil_kg_per_s - hot_kg_per_s  # the coil pushes down, the tap's refill pushes up
    radius_m = (0.25 / (4.0 * math.pi)) ** (1.0 / 3.0)
    layer_loss_w_per_k = 0.36 * 5.0 * math.pi * radius_m**2  # half the side, 4 pi R^2, and one cap
    conduction_w = 1.0 * math.pi * radius_m**2 / (2.0 * radius_m) * (top_c - bottom_c)
    top_w = coil_kg_per_s * 4180.0 * (supply_c - top_c) - conduction_w - layer_loss_w_per_k * (top_c - surrounding_c)
    bottom_w = (
        hot_kg_per_s * 4180.0 * (10.0 - bottom_c)
        + down_kg_per_s * 4180.0 * (top_c - bottom_c)
        + conduction_w
        - layer_loss_w_per_k * (bottom_c - surrounding_c)
    )
    kelvin_per_watt = 60.0 / (124.0 * 4180.0)
    expected_c = (bottom_c + bottom_w * kelvin_per_watt, top_c + top_w * kelvin_per_watt)
    assert result.t_end_c_per_layer == pytest.approx(expected_c, abs=1e-11)
    balance_c = StratifiedLayers.explicit_layer_balance(
        temperatures_c=(bottom_c, top_c),
        coil_ports=tank.coil_ports,
        coil_streams=(Inflow(coil_kg_per_s, supply_c),),
        tap_draw_kg_per_s=result.tap_hot_water_kg_per_s,
        mains_water_temperature_c=DEFAULT_MAINS_C,
        through_flows_kg_per_s=(result.tap_hot_water_kg_per_s - coil_kg_per_s,),
        layer_loss_coefficients_w_per_k=tank.layer_loss_coefficients_w_per_k,
        interlayer_conductance_w_per_k=tank.interlayer_conductance_w_per_k,
        t_amb_c=surrounding_c,
        substep_dt_s=60.0,
        layer_heat_capacity_j_per_k=tank.layer_heat_capacity_j_per_k,
    )
    assert balance_c == pytest.approx(expected_c, abs=1e-11)
    assert result.t_end_c_per_layer == StratifiedLayers.buoyancy_merge(balance_c)
    assert result.coil_return_c_per_coil == (bottom_c,)
    assert result.tap_hot_water_kg_per_s == pytest.approx(hot_kg_per_s, rel=1e-13)


def test_t7_step_length_invariance_60s_vs_900s_vs_3600s() -> None:
    """T7: with constant inputs, one 900 s or 3600 s step matches 15 or 60 steps of 60 s identically."""
    t0 = (15.0, 18.0, 22.0, 28.0, 35.0, 45.0, 52.0, 55.0, 57.0, 59.0)
    streams = (Inflow(0.25, 65.0), Inflow(0.03, 50.0))
    demand = 0.04
    t_amb = 18.0

    tank_60 = make_preset_tank(number_of_layers=10, dt_s=60.0)
    tank_900 = make_preset_tank(number_of_layers=10, dt_s=900.0)
    tank_3600 = make_preset_tank(number_of_layers=10, dt_s=3600.0)

    def run_60s_steps(count: int) -> Tuple[Tuple[float, ...], float, float, float]:
        temps: Tuple[float, ...] = t0
        coil_0 = 0.0
        tap = 0.0
        loss = 0.0
        for _ in range(count):
            r = tank_60.step(t0_c_per_layer=temps, coil_streams=streams, demand_kg_per_s=demand, t_amb_c=t_amb)
            assert r.number_of_substeps == 1
            temps = r.t_end_c_per_layer
            coil_0 += r.coil_heat_j_per_coil[0]
            tap += r.tap_heat_j
            loss += r.loss_j
        return temps, coil_0, tap, loss

    ref_900 = run_60s_steps(15)
    got_900 = tank_900.step(t0_c_per_layer=t0, coil_streams=streams, demand_kg_per_s=demand, t_amb_c=t_amb)
    assert got_900.number_of_substeps == 15
    assert got_900.t_end_c_per_layer == pytest.approx(ref_900[0], abs=1e-12)
    assert got_900.coil_heat_j_per_coil[0] == pytest.approx(ref_900[1], rel=1e-13)
    assert got_900.tap_heat_j == pytest.approx(ref_900[2], rel=1e-13)
    assert got_900.loss_j == pytest.approx(ref_900[3], rel=1e-13)

    ref_3600 = run_60s_steps(60)
    got_3600 = tank_3600.step(t0_c_per_layer=t0, coil_streams=streams, demand_kg_per_s=demand, t_amb_c=t_amb)
    assert got_3600.number_of_substeps == 60
    assert got_3600.t_end_c_per_layer == pytest.approx(ref_3600[0], abs=1e-12)
    assert got_3600.coil_heat_j_per_coil[0] == pytest.approx(ref_3600[1], rel=1e-13)
    assert got_3600.tap_heat_j == pytest.approx(ref_3600[2], rel=1e-13)
    assert got_3600.loss_j == pytest.approx(ref_3600[3], rel=1e-13)


def test_t7_opposing_coil_and_tap_flow_courant_bound() -> None:
    """T7 edge case: opposing downward charge and upward tap demand never underestimates worst-case Courant."""
    tank = make_preset_tank(number_of_layers=5, dt_s=60.0)
    # Charge 0.369 kg/s downward (layers 5->3), tap demand 0.2 kg/s upward (layers 1->5).
    # If tap were closed (m_hot=0), layer 4 outflow is 0.369; if tap were wide open (0.2), layer 4 outflow is 0.169.
    # Worst-case Courant must reflect 0.369, not 0.169.
    co = tank.max_courant_number(coil_flows_kg_per_s=(0.369, 0.0), demand_kg_per_s=0.2)
    assert co == pytest.approx(0.369 * 60.0 / tank.layer_mass_kg, rel=1e-12)


# --- T8: Refusals at build (and no run-time flow refusal) ----------------------------------------------------


@pytest.mark.parametrize("bad_n", [1, 5.0])
def test_t8_refuses_invalid_number_of_layers(bad_n: object) -> None:
    """T8: N below 2 or non-integer is refused at build."""
    with pytest.raises(InvalidNumberOfLayersError):
        make_preset_tank(number_of_layers=bad_n)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_height", [-0.01, 1.01, math.nan])
def test_t8_refuses_port_height_outside_unit_interval(bad_height: float) -> None:
    """T8: any coil height outside [0, 1] or non-finite is refused at build."""
    with pytest.raises(PortHeightOutOfRangeError):
        make_preset_tank(coil_height_fractions=((1.0, bad_height),))
    with pytest.raises(PortHeightOutOfRangeError):
        make_preset_tank(coil_height_fractions=((bad_height, 0.0),))


@pytest.mark.parametrize("pair", [(0.3, 0.6), (0.42, 0.48)])
def test_t8_refuses_coil_whose_outlet_lies_above_inlet(pair: Tuple[float, float]) -> None:
    """T8: a coil whose outlet lies above its inlet (even within one layer) is refused at build."""
    with pytest.raises(InvertedCoilPortsError):
        make_preset_tank(coil_height_fractions=(pair,))


def test_t8_conduction_stability_condition_at_full_step_length() -> None:
    """T8 / T3: 2 UA_cond dt / C_k > 1 is refused at build (N=40 at 3600 s refused, N=20 accepted)."""
    # Preset 250 l tank at 3600 s: N=40 gives 2.37 > 1 (refused), N=20 gives 0.59 (accepted).
    with pytest.raises(ConductionStabilityError):
        make_preset_tank(number_of_layers=40, dt_s=3600.0)
    make_preset_tank(number_of_layers=20, dt_s=3600.0)
    # The number is 0.5912 per W/(m K) at N=20, so it passes 1 at 1.6915 W/(m K).
    make_preset_tank(number_of_layers=20, dt_s=3600.0, lambda_w_per_m_k=1.68)
    with pytest.raises(ConductionStabilityError):
        make_preset_tank(number_of_layers=20, dt_s=3600.0, lambda_w_per_m_k=1.70)


@pytest.mark.parametrize(
    "changes, error",
    [
        ({"dt_s": 0.0}, NonPositiveTimestepError),
        ({"dt_s": -900.0}, NonPositiveTimestepError),
        ({"dt_s": math.nan}, NonPositiveTimestepError),
        ({"tap_temperature_c": 10.0}, ValveTemperatureOrderError),
        ({"tap_temperature_c": 5.0}, ValveTemperatureOrderError),
        ({"volume_in_liter": 0.0}, NonPositiveHeatCapacityError),
        ({"volume_in_liter": -250.0}, NonPositiveHeatCapacityError),
        ({"volume_in_liter": math.nan}, NonPositiveHeatCapacityError),
        ({"heat_transfer_coefficient_w_per_m2_k": -0.1}, NegativeHeatLossCoefficientError),
        ({"effective_vertical_conductivity_w_per_m_k": -0.1}, NegativeHeatLossCoefficientError),
    ],
)
def test_t8_refuses_values_the_step_cannot_integrate_with(changes: Dict[str, float], error: Type[HydronicsError]) -> None:
    """T8: a step length, tap temperature, volume, U-value or conductivity out of its range is refused at build."""
    arguments: Dict[str, Any] = {
        "volume_in_liter": DEFAULT_VOLUME_L,
        "number_of_layers": 10,
        "heat_transfer_coefficient_w_per_m2_k": DEFAULT_U_W_PER_M2_K,
        "effective_vertical_conductivity_w_per_m_k": DEFAULT_LAMBDA_W_PER_M_K,
        "coil_height_fractions": DEFAULT_COIL_HEIGHTS,
        "tap_temperature_c": DEFAULT_TAP_C,
        "mains_water_temperature_c": DEFAULT_MAINS_C,
        "dt_s": 900.0,
    }
    StratifiedLayers.from_tank_geometry(**arguments)
    with pytest.raises(error):
        StratifiedLayers.from_tank_geometry(**{**arguments, **changes})


@pytest.mark.parametrize(
    "field, value, error",
    [
        ("number_of_layers", 1, InvalidNumberOfLayersError),
        ("layer_mass_kg", 0.0, NonPositiveHeatCapacityError),
        ("layer_heat_capacity_j_per_k", 0.0, NonPositiveHeatCapacityError),
        ("layer_loss_coefficients_w_per_k", (0.1,) * 9, StratifiedTankConfigError),
        ("layer_loss_coefficients_w_per_k", (-0.1,) * 10, NegativeHeatLossCoefficientError),
        ("interlayer_conductance_w_per_k", -0.1, NegativeHeatLossCoefficientError),
        ("mains_water_temperature_c", math.nan, ValveTemperatureOrderError),
    ],
)
def test_t8_a_solver_built_without_a_geometry_refuses_the_same_values(field: str, value: Any, error: Type[HydronicsError]) -> None:
    """T8: the solver's own constructor refuses a value the step cannot integrate with, whoever built it."""
    with pytest.raises(error):
        dataclasses.replace(make_preset_tank(), **{field: value})


def test_calls_that_do_not_fit_the_tank_are_refused() -> None:
    """A missing layer or stream, an earlier sub-step count below 1 or a negative draw is refused, not integrated."""
    tank = make_preset_tank(number_of_layers=5, dt_s=60.0)
    streams = (Inflow(0.1, 60.0), Inflow(0.0, 20.0))
    with pytest.raises(ValueError, match="Expected 5 layer temperatures, got 1"):
        tank.step(t0_c_per_layer=(50.0,), coil_streams=streams, demand_kg_per_s=0.0, t_amb_c=20.0)
    with pytest.raises(ValueError, match="Expected 2 coil streams, got 1"):
        tank.step(t0_c_per_layer=(50.0,) * 5, coil_streams=streams[:1], demand_kg_per_s=0.0, t_amb_c=20.0)
    for bad_count in (0, 2.0):
        with pytest.raises(ValueError, match="largest_earlier_number_of_substeps"):
            tank.number_of_substeps(max_courant_number=0.5, largest_earlier_number_of_substeps=bad_count)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="must match coil_flows_kg_per_s length"):
        tank.through_flows(number_of_layers=5, coil_ports=tank.coil_ports, coil_flows_kg_per_s=(0.1,), tap_draw_kg_per_s=0.0)
    with pytest.raises(NegativeMassFlowError):
        tank.through_flows(number_of_layers=5, coil_ports=tank.coil_ports, coil_flows_kg_per_s=(0.1, 0.0), tap_draw_kg_per_s=-0.1)


def test_t8_no_refusal_for_large_flows_or_coarse_steps() -> None:
    """T8 (D6): no flow or coarse step (900 s, 3600 s) is refused; large flows just increase n."""
    for dt_s in (900.0, 3600.0):
        tank = make_preset_tank(number_of_layers=10, dt_s=dt_s)
        res = tank.step(
            t0_c_per_layer=tuple(20.0 + 3.0 * i for i in range(10)),
            coil_streams=(Inflow(5.0, 65.0), Inflow(0.5, 55.0)),
            demand_kg_per_s=0.3,
            t_amb_c=20.0,
        )
        assert res.number_of_substeps >= math.ceil(res.max_courant_number)
        assert abs(energy_balance_residual_j(res)) <= 1e-13 * math.fsum(
            abs(v) for v in (*res.coil_heat_j_per_coil, res.tap_heat_j, res.loss_j, res.stored_energy_change_j)
        )


@pytest.mark.parametrize("bad", [-0.01, math.nan])
def test_t8_refuses_negative_and_nan_flows_and_demand(bad: float) -> None:
    """A coil flow or a tap demand that is negative or no number is refused with hydronics errors."""
    tank = make_preset_tank(number_of_layers=5, dt_s=60.0)
    t0 = (20.0, 30.0, 40.0, 50.0, 60.0)
    with pytest.raises(NegativeMassFlowError):
        tank.step(t0_c_per_layer=t0, coil_streams=(Inflow(bad, 60.0), Inflow(0.0, 20.0)), demand_kg_per_s=0.0, t_amb_c=20.0)
    with pytest.raises(NegativeDemandError):
        tank.step(t0_c_per_layer=t0, coil_streams=(Inflow(0.0, 60.0), Inflow(0.0, 20.0)), demand_kg_per_s=bad, t_amb_c=20.0)


@pytest.mark.parametrize(
    "weights, error, message",
    [
        ((), StratifiedTankConfigError, "at least one"),
        (((0, 1.0),), PortHeightOutOfRangeError, "integer >= 1, got 0"),
        (((2.0, 1.0),), PortHeightOutOfRangeError, "integer >= 1, got 2.0"),
        (((True, 1.0),), PortHeightOutOfRangeError, "integer >= 1, got True"),
        (((1, 1.0), (2, 0.0)), PortHeightOutOfRangeError, "got 0.0"),
        (((1, 1.5), (2, -0.5)), PortHeightOutOfRangeError, "got 1.5"),
        (((1, math.nan), (2, 0.5)), PortHeightOutOfRangeError, "got nan"),
        (((1, math.inf),), PortHeightOutOfRangeError, "got inf"),
        (((3, 0.5), (3, 0.5)), StratifiedTankConfigError, "every layer once"),
        (((1, 0.5), (2, 0.4)), StratifiedTankConfigError, "add up to 1, got 0.9"),
        (((1, 0.5), (2, 0.5 + 1e-12)), StratifiedTankConfigError, "add up to 1"),
    ],
)
def test_t8_a_port_refuses_weights_that_do_not_divide_the_whole_flow(weights: Any, error: Type[HydronicsError], message: str) -> None:
    """T8: no weight, no layer number, a weight that is no share, a layer named twice or a wrong sum is refused, at inlet and outlet."""
    whole = ((1, 1.0),)
    with pytest.raises(error, match=message):
        CoilPorts.refuse_invalid_weights(weights, "inlet_weights")
    with pytest.raises(error, match=f"outlet_weights.*{message}"):
        CoilPorts(inlet_weights=whole, outlet_weights=weights)
    with pytest.raises(error, match=f"inlet_weights.*{message}"):
        CoilPorts(inlet_weights=weights, outlet_weights=whole)


def test_t8_a_port_takes_the_weights_of_any_height() -> None:
    """T8: the rounding of a height's two weights never makes the port refuse them."""
    rng = random.Random(41)
    for _ in range(2000):
        CoilPorts.refuse_invalid_weights(StratifiedLayers.height_weights(rng.random(), rng.randint(2, 40)), "inlet_weights")


def test_t8_a_tank_refuses_a_port_above_its_top_layer_and_water_that_a_coil_moves_upward() -> None:
    """T8: a port in layer 11 of 10 is refused, and so is a coil that moves water upward across any boundary.

    The second coil's inlet and outlet have the same mean height, layer 5; but half of the outlet lies above the inlet, and
    the water for it would rise from layer 5 to layer 6.
    """
    layer_5, around_layer_5 = ((5, 1.0),), ((4, 0.5), (6, 0.5))
    above_the_top = CoilPorts(inlet_weights=((11, 1.0),), outlet_weights=layer_5)
    with pytest.raises(PortHeightOutOfRangeError, match="layer 11 of a tank of 10 layers"):
        dataclasses.replace(make_preset_tank(), coil_ports=(above_the_top,))
    partly_upward = CoilPorts(inlet_weights=layer_5, outlet_weights=around_layer_5)
    with pytest.raises(InvertedCoilPortsError, match="moves water upward"):
        dataclasses.replace(make_preset_tank(), coil_ports=(partly_upward,))
    dataclasses.replace(make_preset_tank(), coil_ports=(partly_upward,), allow_upward_circuits=True)


# --- Ports between the centres of two layers -----------------------------------------------------------------


def test_a_coil_between_two_layers_moves_its_shares_across_each_boundary() -> None:
    """1 kg/s from an inlet at 0.7 to an outlet at 0.2 of ten layers sinks by halves at both ends; the tap adds its draw everywhere."""
    tank = make_preset_tank(number_of_layers=10, coil_height_fractions=((0.7, 0.2),))
    assert tank.coil_ports[0].inlet_weights == ((7, 0.5), (8, 0.5))
    assert tank.coil_ports[0].outlet_weights == ((2, 0.5), (3, 0.5))
    coil_alone = (0.0, -0.5, -1.0, -1.0, -1.0, -1.0, -0.5, 0.0, 0.0)
    for tap_draw_kg_per_s in (0.0, 0.25):
        flows = StratifiedLayers.through_flows(
            number_of_layers=10, coil_ports=tank.coil_ports, coil_flows_kg_per_s=(1.0,), tap_draw_kg_per_s=tap_draw_kg_per_s
        )
        assert flows == pytest.approx([flow + tap_draw_kg_per_s for flow in coil_alone], abs=1e-14)


def test_fractional_coil_ports_continuous_sweep_and_exact_closure_across_layer_counts() -> None:
    """Sweeping fractional coil port heights gives continuous return/heat and exact closure across N in {2, 5, 10, 20}."""
    # Sweep primary outlet height smoothly across layer boundaries at N = 5 (0.20, 0.40, 0.60).
    t0 = (15.0, 22.0, 38.0, 54.0, 60.0)
    prev_ret = None
    prev_heat = None
    for idx in range(21):
        h_out = 0.30 + 0.01 * idx  # 0.30 .. 0.50, crossing the 0.40 layer boundary
        tank = make_preset_tank(number_of_layers=5, dt_s=900.0, coil_height_fractions=((0.92, h_out),))
        res = tank.step(t0_c_per_layer=t0, coil_streams=(Inflow(0.25, 65.0),), demand_kg_per_s=0.03, t_amb_c=18.0)
        assert_energy_closes(tank, t0, res)
        expected_heat = 0.25 * 4180.0 * (65.0 - res.coil_return_c_per_coil[0]) * 900.0  # kg/s * J/(kg K) * K * s
        assert res.coil_heat_j_per_coil[0] == pytest.approx(expected_heat, rel=1e-14)
        if prev_ret is not None and prev_heat is not None:
            # Smooth, monotone response: moving outlet up by 0.01 raises return and lowers heat with no jump at 0.40.
            assert 0.0 < res.coil_return_c_per_coil[0] - prev_ret < 1.5
            assert 0.0 < prev_heat - res.coil_heat_j_per_coil[0] < 1.5e6
        prev_ret = res.coil_return_c_per_coil[0]
        prev_heat = res.coil_heat_j_per_coil[0]

    # Exact energy closure and per-layer mass conservation for random fractional heights across N in {2, 5, 10, 20}.
    rng = random.Random(9843)
    for n_layers in (2, 5, 10, 20):
        for allow_upward in (False, True):
            for _ in range(15):
                h_a = rng.uniform(0.0, 1.0)
                h_b = rng.uniform(0.0, 1.0)
                if not allow_upward and h_b > h_a:
                    h_a, h_b = h_b, h_a
                h_c = rng.uniform(0.0, 1.0)
                h_d = rng.uniform(0.0, 1.0)
                if not allow_upward and h_d > h_c:
                    h_c, h_d = h_d, h_c
                tank = StratifiedLayers.from_tank_geometry(
                    volume_in_liter=DEFAULT_VOLUME_L,
                    number_of_layers=n_layers,
                    heat_transfer_coefficient_w_per_m2_k=DEFAULT_U_W_PER_M2_K,
                    effective_vertical_conductivity_w_per_m_k=DEFAULT_LAMBDA_W_PER_M_K,
                    coil_height_fractions=((h_a, h_b), (h_c, h_d)),
                    tap_temperature_c=DEFAULT_TAP_C,
                    mains_water_temperature_c=DEFAULT_MAINS_C,
                    dt_s=900.0,
                    allow_upward_circuits=allow_upward,
                )
                profile = tuple(rng.uniform(12.0, 75.0) for _ in range(n_layers))
                streams = (Inflow(rng.uniform(0.0, 0.4), rng.uniform(25.0, 75.0)), Inflow(rng.uniform(0.0, 0.15), rng.uniform(20.0, 80.0)))
                demand = rng.uniform(0.0, 0.12)
                res = tank.step(t0_c_per_layer=profile, coil_streams=streams, demand_kg_per_s=demand, t_amb_c=18.0)
                assert_energy_closes(tank, profile, res)
                for stream, t_ret, q_j in zip(streams, res.coil_return_c_per_coil, res.coil_heat_j_per_coil, strict=True):
                    expected_heat = stream.mass_flow_kg_per_s * 4180.0 * (stream.temperature_c - t_ret) * 900.0
                    assert q_j == pytest.approx(expected_heat, rel=1e-13)

                # Per-layer mass balance: total inflow == total outflow for every layer.
                flows = StratifiedLayers.through_flows(
                    number_of_layers=n_layers,
                    coil_ports=tank.coil_ports,
                    coil_flows_kg_per_s=tuple(s.mass_flow_kg_per_s for s in streams),
                    tap_draw_kg_per_s=demand,
                )
                outflows = StratifiedLayers.layer_outflows_kg_per_s(
                    number_of_layers=n_layers,
                    coil_ports=tank.coil_ports,
                    coil_flows_kg_per_s=tuple(s.mass_flow_kg_per_s for s in streams),
                    tap_draw_kg_per_s=demand,
                )
                inflows = [0.0] * n_layers
                inflows[0] += demand
                for ports, stream in zip(tank.coil_ports, streams, strict=True):
                    for layer, w in ports.inlet_weights:
                        inflows[layer - 1] += stream.mass_flow_kg_per_s * w
                for b_idx, f_val in enumerate(flows):
                    if f_val > 0.0:
                        inflows[b_idx + 1] += f_val
                    elif f_val < 0.0:
                        inflows[b_idx] += -f_val
                assert inflows == pytest.approx(list(outflows), abs=1e-13)
