"""Unit tests T1 to T8 and T14 of the pure sub-stepped stratified DHW layer solver.

Covers ``hisim.components.stratified_dhw_storage.layers`` against every property in §6 of
``roadmap/stratified_water_storage_spec.md``:

* T1 — energy closure per step over random profiles (including inverted), N in {2, 5, 10, 20}, dt in {60, 900, 3600} s
* T2 — pure transport (plug flow, half-layer step, §4.3 60 s & 900 s worked steps, single-layer coil)
* T3 — pure conduction (two-layer step, first-order convergence to exact exponential, build stability refusal)
* T4 — tap draw (above T_warm, below T_warm unmet share, at/below T_cold, 3600 s draw emptying top layer)
* T5 — buoyancy inversion merge (pairwise, fully inverted, energy conservation, monotone untouched, plume heating)
* T6 — same standby loss and total UA as the mixed node
* T7 — combined sub-step rule (flow-free, 60 s floor, Courant guard, running maximum, n=1 identity, step-length
       invariance, and save/restore/simulate pass-lifecycle driver)
* T8 — build-time refusals (N < 2 / non-int, heights outside [0, 1], inverted coil, conduction stability at dt, and
       no refusal for large flows or coarse steps)
* T14 — ``layer_of_height`` boundary mapping and floating-point boundary guard
"""

import math
import random
from typing import List, Tuple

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
)
from hisim.hydronics import Inflow, MixedNode, NegativeDemandError, NegativeMassFlowError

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
    t_scale = max(max(abs(t) for t in t0), max(abs(t) for t in result.t_end_c_per_layer), 1.0)
    internal_energy_scale = tank.number_of_layers * tank.layer_heat_capacity_j_per_k * t_scale
    # Float64 rounding of T_k + dT_k over n sub-steps leaves O(n * C_total * ulp(T_scale)) J (~1e-9 to 1e-8 J = ~1e-12 Wh).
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

        # Each coil heat matches circuit_power_w(m, T_sup, T_ret_mean) * dt to the bit.
        for stream, t_ret, heat_j in zip(
            streams, result.coil_return_c_per_coil, result.coil_heat_j_per_coil, strict=True
        ):
            expected_heat_j = (
                hydronics.circuit_power_w(
                    mass_flow_kg_per_s=stream.mass_flow_kg_per_s,
                    t_supply_c=stream.temperature_c,
                    t_return_c=t_ret,
                )
                * dt_s
            )
            assert heat_j == expected_heat_j

        # End profile is always monotone non-decreasing after buoyancy merge.
        assert all(
            low <= high for low, high in zip(result.t_end_c_per_layer, result.t_end_c_per_layer[1:], strict=False)
        )

        # Combined rule check.
        if flow_free:
            assert result.number_of_substeps == 1
            assert result.max_courant_number == 0.0
        else:
            assert result.number_of_substeps >= max(floor_n, n_max, math.ceil(result.max_courant_number))


def test_t1_strict_closure_typical_dhw_steps() -> None:
    """T1: typical domestic hot-water steps close well below 1e-10 Wh (float64 machine precision)."""
    rng = random.Random(42)
    for n_layers in (2, 5, 10, 20):
        for dt_s in (60.0, 900.0):
            tank = make_preset_tank(number_of_layers=n_layers, dt_s=dt_s)
            for _ in range(25):
                t0 = tuple(rng.uniform(15.0, 75.0) for _ in range(n_layers))
                streams = (
                    Inflow(rng.uniform(0.0, 0.37), rng.uniform(55.0, 70.0)),
                    Inflow(rng.uniform(0.0, 0.05), rng.uniform(25.0, 75.0)),
                )
                result = tank.step(
                    t0_c_per_layer=t0,
                    coil_streams=streams,
                    demand_kg_per_s=rng.uniform(0.0, 0.15),
                    t_amb_c=20.0,
                )
                assert_energy_closes(tank, t0, result)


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
    assert tank.coil_ports == (CoilPorts.from_layers(3, 3),)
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
    expected_demand_heat_j = hydronics.circuit_power_w(mass_flow_kg_per_s=demand, t_supply_c=40.0, t_return_c=10.0) * 60.0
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
    # Verify exact agreement with 60 consecutive 60 s steps (same total unmet and delivered heat).
    temps: Tuple[float, ...] = (15.0, 15.0, 15.0, 25.0, 60.0)
    sum_tap_j = 0.0
    sum_unmet_j = 0.0
    for _ in range(60):
        step_i = tank_60.step(t0_c_per_layer=temps, coil_streams=(Inflow(0.0, 0.0),), demand_kg_per_s=0.05, t_amb_c=20.0)
        temps = step_i.t_end_c_per_layer
        sum_tap_j += step_i.tap_heat_j
        sum_unmet_j += step_i.tap_unmet_heat_j
    assert res_long.t_end_c_per_layer == pytest.approx(temps, abs=1e-12)
    assert res_long.tap_heat_j == pytest.approx(sum_tap_j, rel=1e-13)
    assert res_long.tap_unmet_heat_j == pytest.approx(sum_unmet_j, rel=1e-13)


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


def test_t7_combined_rule_substep_counts_and_n1_identity() -> None:
    """T7: flow-free n=1, 60 s floor, Courant guard, running maximum, and n=1 bit-identity."""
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
        assert res.tap_heat_j == 0.0
        assert_energy_closes(tank, tuple(20.0 + 4.0 * i for i in range(10)), res)

    # Floor of 15 at 900 s for trickle flow (1e-6 kg/s) and tap draw alone; floor of 60 at 3600 s.
    tank_900 = make_preset_tank(number_of_layers=10, dt_s=900.0)
    assert tank_900.number_of_substeps(coil_flows_kg_per_s=(1e-6, 0.0), demand_kg_per_s=0.0) == 15
    assert tank_900.number_of_substeps(coil_flows_kg_per_s=(0.0, 0.0), demand_kg_per_s=0.05) == 15
    tank_3600 = make_preset_tank(number_of_layers=10, dt_s=3600.0)
    assert tank_3600.number_of_substeps(coil_flows_kg_per_s=(1e-6, 0.0), demand_kg_per_s=0.0) == 60

    # Guard above the floor: 1.0 kg/s at 900 s with M_k = 49.6 kg (1000 l, N = 20) -> Co = 18.145 -> n = 19.
    tank_guard = make_preset_tank(volume_in_liter=1000.0, number_of_layers=20, dt_s=900.0)
    assert tank_guard.layer_mass_kg == pytest.approx(49.6, rel=1e-12)
    co = tank_guard.max_courant_number(coil_flows_kg_per_s=(1.0, 0.0), demand_kg_per_s=0.0)
    assert co == pytest.approx(900.0 / 49.6, rel=1e-12)
    assert tank_guard.number_of_substeps(coil_flows_kg_per_s=(1.0, 0.0), demand_kg_per_s=0.0) == 19
    assert (
        tank_guard.number_of_substeps(
            coil_flows_kg_per_s=(1.0, 0.0), demand_kg_per_s=0.0, largest_earlier_number_of_substeps=25
        )
        == 25
    )
    assert (
        tank_guard.number_of_substeps(
            coil_flows_kg_per_s=(0.1, 0.0), demand_kg_per_s=0.0, largest_earlier_number_of_substeps=19
        )
        == 19
    )

    # At 60 s and N=10 (M_k = 24.8 kg): 0.369 kg/s gives Co = 0.89 -> n=1; 0.59 kg/s gives Co = 1.43 -> n=2.
    tank_60 = make_preset_tank(number_of_layers=10, dt_s=60.0)
    assert tank_60.number_of_substeps(coil_flows_kg_per_s=(0.369, 0.0), demand_kg_per_s=0.0) == 1
    assert tank_60.number_of_substeps(coil_flows_kg_per_s=(0.59, 0.0), demand_kg_per_s=0.0) == 2

    # At n=1, step() equals a single explicit sub-step + buoyancy_merge bit for bit.
    t0 = tuple(20.0 + 4.0 * i for i in range(10))
    streams = (Inflow(0.369, 63.0), Inflow(0.02, 55.0))
    res_step = tank_60.step(t0_c_per_layer=t0, coil_streams=streams, demand_kg_per_s=0.05, t_amb_c=20.0)
    assert res_step.number_of_substeps == 1
    valve = hydronics.mixing_valve_draw(t_tank_c=t0[-1], t_warm_c=40.0, t_cold_c=10.0, demand_kg_per_s=0.05)
    direct_flows = StratifiedLayers.through_flows(
        number_of_layers=10,
        coil_ports=tank_60.coil_ports,
        coil_flows_kg_per_s=(0.369, 0.02),
        tap_draw_kg_per_s=valve.hot_water_kg_per_s,
    )
    direct_end = StratifiedLayers.buoyancy_merge(
        StratifiedLayers.explicit_layer_balance(
            temperatures_c=t0,
            coil_ports=tank_60.coil_ports,
            coil_streams=streams,
            tap_draw_kg_per_s=valve.hot_water_kg_per_s,
            mains_water_temperature_c=10.0,
            through_flows_kg_per_s=direct_flows,
            layer_loss_coefficients_w_per_k=tank_60.layer_loss_coefficients_w_per_k,
            interlayer_conductance_w_per_k=tank_60.interlayer_conductance_w_per_k,
            t_amb_c=20.0,
            substep_dt_s=60.0,
            layer_heat_capacity_j_per_k=tank_60.layer_heat_capacity_j_per_k,
        )
    )
    assert res_step.t_end_c_per_layer == direct_end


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


def test_t7_running_maximum_pass_lifecycle_driver() -> None:
    """T7: pass lifecycle mimicking i_save_state / i_restore_state / i_simulate gives 19 -> 19 -> 1 -> 19 then 15."""
    tank = make_preset_tank(volume_in_liter=1000.0, number_of_layers=20, dt_s=900.0)

    class PassLifecycleDriver:
        """Minimal state + running-maximum holder exercising the exact §4.8 simulator hook semantics."""

        def __init__(self, initial: Tuple[float, ...]) -> None:
            self.state = initial
            self.previous_state = initial
            self.largest_number_of_substeps = 1

        def save_state(self) -> None:
            self.previous_state = self.state
            self.largest_number_of_substeps = 1

        def restore_state(self) -> None:
            self.state = self.previous_state

        def simulate(self, primary_flow: float) -> LayerStep:
            step_result = tank.step(
                t0_c_per_layer=self.state,
                coil_streams=(Inflow(primary_flow, 65.0), Inflow(0.0, 20.0)),
                demand_kg_per_s=0.0,
                t_amb_c=20.0,
                largest_earlier_number_of_substeps=self.largest_number_of_substeps,
            )
            self.largest_number_of_substeps = max(self.largest_number_of_substeps, step_result.number_of_substeps)
            self.state = step_result.t_end_c_per_layer
            return step_result

    initial_profile = tuple(20.0 + 2.0 * i for i in range(20))
    driver = PassLifecycleDriver(initial_profile)

    # Step 1, pass 1: 1.0 kg/s raises n to 19.
    driver.save_state()
    driver.restore_state()
    p1 = driver.simulate(1.0)
    assert p1.number_of_substeps == 19
    assert_energy_closes(tank, initial_profile, p1)

    # Step 1, pass 2: smaller flow 0.2 kg/s still runs 19, while state rolled back to initial_profile.
    driver.restore_state()
    assert driver.state == initial_profile
    p2 = driver.simulate(0.2)
    assert p2.number_of_substeps == 19
    assert_energy_closes(tank, initial_profile, p2)

    # Step 1, pass 3: flow-free pass runs n=1, leaves n_max at 19, and closes balance.
    driver.restore_state()
    p3 = driver.simulate(0.0)
    assert p3.number_of_substeps == 1
    assert driver.largest_number_of_substeps == 19
    assert_energy_closes(tank, initial_profile, p3)

    # Step 1, pass 4: flowing pass resumes at n_max=19.
    driver.restore_state()
    p4 = driver.simulate(0.2)
    assert p4.number_of_substeps == 19
    assert p4.t_end_c_per_layer == p2.t_end_c_per_layer

    # Step 2: save_state resets n_max to 1, so 0.2 kg/s starts at the floor 15.
    driver.save_state()
    assert driver.largest_number_of_substeps == 1
    driver.restore_state()
    next_step = driver.simulate(0.2)
    assert next_step.number_of_substeps == 15


# --- T8: Refusals at build (and no run-time flow refusal) ----------------------------------------------------


@pytest.mark.parametrize("bad_n", [0, 1, -3, 5.0, 5.5, True, False])
def test_t8_refuses_invalid_number_of_layers(bad_n: object) -> None:
    """T8: N below 2 or non-integer (including bool) is refused at build."""
    with pytest.raises(InvalidNumberOfLayersError):
        make_preset_tank(number_of_layers=bad_n)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_height", [-0.01, 1.01, math.nan, math.inf, -math.inf])
def test_t8_refuses_port_height_outside_unit_interval(bad_height: float) -> None:
    """T8: any coil height outside [0, 1] or non-finite is refused at build."""
    with pytest.raises(PortHeightOutOfRangeError):
        make_preset_tank(coil_height_fractions=((1.0, bad_height),))
    with pytest.raises(PortHeightOutOfRangeError):
        make_preset_tank(coil_height_fractions=((bad_height, 0.0),))


@pytest.mark.parametrize("pair", [(0.3, 0.6), (0.42, 0.48), (0.0, 0.1)])
def test_t8_refuses_coil_whose_outlet_lies_above_inlet(pair: Tuple[float, float]) -> None:
    """T8: a coil whose outlet lies above its inlet (even within one layer) is refused at build."""
    with pytest.raises(InvertedCoilPortsError):
        make_preset_tank(coil_height_fractions=(pair,))


def test_t8_conduction_stability_condition_at_full_step_length() -> None:
    """T8 / T3: 2 UA_cond dt / C_k > 1 is refused at build (N=40 at 3600 s refused, N=20 & N=10 accepted)."""
    # Preset 250 l tank at 3600 s: N=40 gives 2.37 > 1 (refused), N=20 gives 0.59 (accepted), N=10 gives 0.15.
    with pytest.raises(ConductionStabilityError):
        make_preset_tank(number_of_layers=40, dt_s=3600.0)
    make_preset_tank(number_of_layers=20, dt_s=3600.0)
    make_preset_tank(number_of_layers=10, dt_s=3600.0)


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


def test_t8_refuses_negative_flows_and_negative_demand() -> None:
    """Negative coil flows and negative tap demand are refused with hydronics errors."""
    tank = make_preset_tank(number_of_layers=5, dt_s=60.0)
    t0 = (20.0, 30.0, 40.0, 50.0, 60.0)
    with pytest.raises(NegativeMassFlowError):
        tank.step(t0_c_per_layer=t0, coil_streams=(Inflow(-0.1, 60.0), Inflow(0.0, 20.0)), demand_kg_per_s=0.0, t_amb_c=20.0)
    with pytest.raises(NegativeDemandError):
        tank.step(t0_c_per_layer=t0, coil_streams=(Inflow(0.0, 60.0), Inflow(0.0, 20.0)), demand_kg_per_s=-0.01, t_amb_c=20.0)


# --- T14: layer_of_height ------------------------------------------------------------------------------------


def test_t14_layer_of_height_boundaries_defaults_and_float_guard() -> None:
    """T14: boundary goes to layer below, default heights at N=5/10/20, float-product guard, and range refusal."""
    # N = 10 boundary cases from §6 T14
    assert StratifiedLayers.layer_of_height(0.0, 10) == 1
    assert StratifiedLayers.layer_of_height(0.1, 10) == 1
    assert StratifiedLayers.layer_of_height(0.11, 10) == 2
    assert StratifiedLayers.layer_of_height(0.19, 10) == 2
    assert StratifiedLayers.layer_of_height(0.5, 10) == 5
    assert StratifiedLayers.layer_of_height(0.7, 10) == 7
    assert StratifiedLayers.layer_of_height(1.0, 10) == 10

    # Six default heights (primary in/out, secondary in/out, upper/lower pockets) at N = 5, 10, 20
    default_heights = (1.0, 0.5, 0.25, 0.0, 0.7, 0.1)
    assert tuple(StratifiedLayers.layer_of_height(h, 5) for h in default_heights) == (5, 3, 2, 1, 4, 1)
    assert tuple(StratifiedLayers.layer_of_height(h, 10) for h in default_heights) == (10, 5, 3, 1, 7, 1)
    assert tuple(StratifiedLayers.layer_of_height(h, 20) for h in default_heights) == (20, 10, 5, 1, 14, 2)

    # Floating-point product just above a whole number: 0.07 * 100 = 7.000000000000001 -> layer 7, not 8
    assert 0.07 * 100 > 7.0
    assert StratifiedLayers.layer_of_height(0.07, 100) == 7

    # Out-of-range heights refused
    for bad in (-1e-6, 1.0 + 1e-6, math.nan, math.inf):
        with pytest.raises(PortHeightOutOfRangeError):
            StratifiedLayers.layer_of_height(bad, 10)


# --- Fractional port & sensor heights (hisim-stratified-fractional-heights-9b4e) -----------------------------


def test_fractional_height_weights_endpoints_linear_exactness_and_continuity() -> None:
    """``height_weights`` and ``read_height`` clamp at endpoints, interpolate linearly between centres, and are continuous."""
    for n_layers in (2, 5, 10, 20):
        # Endpoint clamping: h = 0.0 and h <= 0.5/N map to layer 1; h = 1.0 and h >= 1 - 0.5/N map to layer N.
        assert StratifiedLayers.height_weights(0.0, n_layers) == ((1, 1.0),)
        assert StratifiedLayers.height_weights(0.5 / n_layers, n_layers) == ((1, 1.0),)
        assert StratifiedLayers.height_weights(1.0, n_layers) == ((n_layers, 1.0),)
        assert StratifiedLayers.height_weights(1.0 - 0.5 / n_layers, n_layers) == ((n_layers, 1.0),)

        # Exact layer centres collapse to a single weight 1.0.
        for layer in range(1, n_layers + 1):
            center = (layer - 0.5) / n_layers
            assert StratifiedLayers.height_weights(center, n_layers) == ((layer, 1.0),)

        # Linear temperature profile T(h) = 15 + 50 * h is reproduced identically across [0.5/N, 1 - 0.5/N].
        linear_temps = tuple(15.0 + 50.0 * (layer - 0.5) / n_layers for layer in range(1, n_layers + 1))
        assert StratifiedLayers.read_height(linear_temps, 0.0) == linear_temps[0]
        assert StratifiedLayers.read_height(linear_temps, 1.0) == linear_temps[-1]
        for step_idx in range(101):
            h = step_idx / 100.0
            weights = StratifiedLayers.height_weights(h, n_layers)
            assert math.fsum(w for _, w in weights) == pytest.approx(1.0, abs=1e-14)
            assert all(w > 0.0 for _, w in weights)
            if 0.5 / n_layers <= h <= 1.0 - 0.5 / n_layers:
                assert StratifiedLayers.read_height(linear_temps, h) == pytest.approx(15.0 + 50.0 * h, abs=1e-12)

    # Continuity sweep across layer boundaries at N = 5 on a sharp step profile (no jumps as h crosses 0.2, 0.4, ...).
    sharp_profile = (15.0, 20.0, 45.0, 58.0, 62.0)
    dh = 0.005
    prev = StratifiedLayers.read_height(sharp_profile, 0.0)
    max_slope = max(abs(b - a) for a, b in zip(sharp_profile, sharp_profile[1:], strict=False)) * len(sharp_profile)
    for idx in range(1, int(round(1.0 / dh)) + 1):
        curr = StratifiedLayers.read_height(sharp_profile, idx * dh)
        assert abs(curr - prev) <= max_slope * dh + 1e-11
        prev = curr

    # Out-of-range heights and invalid N refused.
    for bad_h in (-1e-6, 1.0 + 1e-6, math.nan, math.inf):
        with pytest.raises(PortHeightOutOfRangeError):
            StratifiedLayers.height_weights(bad_h, 10)
    with pytest.raises(InvalidNumberOfLayersError):
        StratifiedLayers.height_weights(0.5, 0)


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
        expected_heat = (
            hydronics.circuit_power_w(
                mass_flow_kg_per_s=0.25, t_supply_c=65.0, t_return_c=res.coil_return_c_per_coil[0]
            )
            * 900.0
        )
        assert res.coil_heat_j_per_coil[0] == expected_heat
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
                    assert (
                        q_j
                        == hydronics.circuit_power_w(
                            mass_flow_kg_per_s=stream.mass_flow_kg_per_s,
                            t_supply_c=stream.temperature_c,
                            t_return_c=t_ret,
                        )
                        * 900.0
                    )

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


def test_interval_weights_uniform_full_tank_exact_linear_mean_and_monotonicity() -> None:
    """``interval_weights`` integrates ``read_height`` exactly and stays bounded by its endpoints on monotone profiles."""
    for n_layers in (2, 5, 10, 20):
        full_w = StratifiedLayers.interval_weights(0.0, 1.0, n_layers)
        assert len(full_w) == n_layers
        for layer, weight in full_w:
            assert weight == pytest.approx(1.0 / n_layers, abs=1e-13)

        # On a linear profile T(h) = 15 + 40 * h, the [0.5, 0.7] mean is exact midpoint 15 + 40 * 0.60 for N >= 5.
        linear = tuple(15.0 + 40.0 * (layer - 0.5) / n_layers for layer in range(1, n_layers + 1))
        cc_w = StratifiedLayers.interval_weights(0.5, 0.7, n_layers)
        assert math.fsum(w for _, w in cc_w) == pytest.approx(1.0, abs=1e-14)
        cc_val = StratifiedLayers.weighted_temperature(linear, cc_w)
        if n_layers >= 5:
            assert cc_val == pytest.approx(15.0 + 40.0 * 0.60, abs=1e-12)
        assert StratifiedLayers.read_height(linear, 0.5) <= cc_val <= StratifiedLayers.read_height(linear, 0.7)
