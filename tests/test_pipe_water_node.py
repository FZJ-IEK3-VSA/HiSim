"""Unit tests for the analytical pipe-water node (``hisim.components.heat_distribution_system.pipe_water_node``)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, Tuple

import numpy as np
import pytest
import yaml

from hisim.calculation_scope import CalculationScope
from hisim.components.heat_distribution_system.pipe_water_node import PipeWaterDrawDidNotConvergeError, PipeWaterNode
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system
from hisim.hydronics import NegativeHeatLossCoefficientError, NegativeMassFlowError, NonPositiveHeatCapacityError, Water


@pytest.mark.base
def test_pipe_water_heat_capacity_matches_16mm_pipe_geometry() -> None:
    """Catches a wrong pipe geometry: 121.2 m² with 8.8 m/m² of 16 mm pipe hold 214.4 kg of water, 0.89 MJ/K.

    1066.56 m of pipe times its 2.0106e-4 m² of cross section are 0.21444 m³; with the water values of the code the
    heat capacity is that volume times its density and 4180 J/(kg K).
    """
    heat_capacity = PipeWaterNode.heat_capacity_in_joule_per_kelvin(121.2)
    assert heat_capacity / (Water.DENSITY_KG_PER_M3 * Water.SPECIFIC_HEAT_J_PER_KG_K) == pytest.approx(0.21444, rel=1e-4)
    assert heat_capacity == pytest.approx(889_207.0, rel=1e-6)


@pytest.mark.base
@pytest.mark.parametrize("dt_s", [60.0, 900.0, 3600.0, 86400.0])
def test_pipe_water_node_closes_energy_balance_and_stays_bounded_at_every_timestep(dt_s: float) -> None:
    """Generator inflow minus emitter delivery equals pipe-water stored change identically, with no overshoot at 3600 s."""
    node = PipeWaterNode.for_floor_area(121.2)
    t0_c = 21.0
    t_in_c = 35.0
    m_kg_s = 0.27
    q_del_w = 7900.0
    t_inf_c = t_in_c - q_del_w / (m_kg_s * Water.SPECIFIC_HEAT_J_PER_KG_K)

    step = node.step(t0_c=t0_c, t_in_c=t_in_c, mass_flow_kg_per_s=m_kg_s, heat_delivered_w=q_del_w, dt_s=dt_s)

    assert step.heat_in_j - q_del_w * dt_s == pytest.approx(step.stored_change_j, rel=1e-12, abs=1e-9)
    assert min(t0_c, t_inf_c) <= step.t_mean_c <= max(t0_c, t_inf_c)
    assert min(t0_c, t_inf_c) <= step.t_end_c <= max(t0_c, t_inf_c)
    # the exact solution, written out: the water closes in on its equilibrium by exp(-m c dt / C)
    remaining_share = math.exp(-m_kg_s * Water.SPECIFIC_HEAT_J_PER_KG_K * dt_s / node.heat_capacity_j_per_k)
    assert step.t_end_c == pytest.approx(t_inf_c + (t0_c - t_inf_c) * remaining_share, rel=1e-9)


@pytest.mark.base
def test_pipe_water_node_cooling_closes_with_negative_delivered_heat() -> None:
    """Water at 20 °C cooled by 0.27 kg/s at 16 °C while the emitters take 2000 W from the room closes its balance.

    It cools towards 16 °C + 2000 W / (0.27 kg/s * 4180 J/(kg K)) = 17.77 °C and does not fall below it.
    """
    dt_s = 900.0
    q_del_w = -2000.0
    step = PipeWaterNode.for_floor_area(121.2).step(t0_c=20.0, t_in_c=16.0, mass_flow_kg_per_s=0.27, heat_delivered_w=q_del_w, dt_s=dt_s)
    assert step.heat_in_j - q_del_w * dt_s == pytest.approx(step.stored_change_j, rel=1e-12, abs=1e-9)
    assert 17.77 < step.t_end_c < step.t_mean_c < 20.0


@pytest.mark.base
def test_the_flowing_step_refuses_a_mass_flow_that_is_not_above_zero() -> None:
    """Catches a division by a flow of zero or non-finite flow: standing water has its own step."""
    node = PipeWaterNode.for_floor_area(121.2)
    for mass_flow_kg_per_s in (-0.1, 0.0, math.nan, math.inf, -math.inf):
        with pytest.raises(NegativeMassFlowError):
            node.step(t0_c=21.0, t_in_c=35.0, mass_flow_kg_per_s=mass_flow_kg_per_s, heat_delivered_w=0.0, dt_s=900.0)


@pytest.mark.base
@pytest.mark.parametrize("floor_area_in_m2", [0.0, -1.0, math.nan, math.inf])
def test_every_quantity_of_the_floor_area_refuses_an_area_that_is_none(floor_area_in_m2: float) -> None:
    """Catches a NaN or zero floor area that ends as a NaN or zero heat capacity or conductance."""
    for quantity in (PipeWaterNode.pipe_length_in_meter, PipeWaterNode.heat_capacity_in_joule_per_kelvin, PipeWaterNode.standing_conductance_in_watt_per_kelvin):
        with pytest.raises(ValueError, match="floor_area_in_m2"):
            quantity(floor_area_in_m2)


@pytest.mark.base
def test_the_node_refuses_constants_it_cannot_be_integrated_with() -> None:
    """The heat capacity is finite and above 0, the conductance finite and at least 0; a node without a conductance is allowed."""
    for heat_capacity_j_per_k in (0.0, -1.0, math.nan, math.inf):
        with pytest.raises(NonPositiveHeatCapacityError):
            PipeWaterNode(heat_capacity_j_per_k=heat_capacity_j_per_k, standing_conductance_w_per_k=300.0)
    for standing_conductance_w_per_k in (-1.0, math.nan, math.inf):
        with pytest.raises(NegativeHeatLossCoefficientError):
            PipeWaterNode(heat_capacity_j_per_k=8.9e5, standing_conductance_w_per_k=standing_conductance_w_per_k)
    assert PipeWaterNode(heat_capacity_j_per_k=8.9e5, standing_conductance_w_per_k=0.0).standing_conductance_w_per_k == 0.0


@pytest.mark.base
def test_advance_part_of_a_step_matches_step_and_standing_step_at_endpoints() -> None:
    """At fraction 1 with flow it matches step(); at zero flow it matches standing_step() and refuses nonzero heat."""
    node = PipeWaterNode.for_floor_area(121.2)
    flowing = node.advance_part_of_a_step(
        running_fraction=1.0, t0_c=21.0, t_in_c=35.0, mass_flow_kg_per_s=0.27, heat_delivered_w=7900.0, room_temperature_c=20.0, dt_s=900.0
    )
    assert flowing == node.step(t0_c=21.0, t_in_c=35.0, mass_flow_kg_per_s=0.27, heat_delivered_w=7900.0, dt_s=900.0)
    standing = node.advance_part_of_a_step(
        running_fraction=1.0, t0_c=34.0, t_in_c=35.0, mass_flow_kg_per_s=0.0, heat_delivered_w=0.0, room_temperature_c=20.0, dt_s=900.0
    )
    assert standing == node.standing_step(t0_c=34.0, room_temperature_c=20.0, dt_s=900.0)
    assert standing.t_end_c == pytest.approx(28.210, abs=1e-3) and standing.heat_in_j == 0.0
    with pytest.raises(ValueError, match="heat_delivered_w must be 0 W"):
        node.advance_part_of_a_step(
            running_fraction=1.0, t0_c=34.0, t_in_c=35.0, mass_flow_kg_per_s=0.0, heat_delivered_w=500.0, room_temperature_c=20.0, dt_s=900.0
        )


def _run_bufferless_week(
    tmp_path: Path, rel_yaml: str, seconds_per_timestep: int, *, radiators: bool = False
) -> Tuple[float, float, float, float]:
    """Run one January week of a bufferless twin and return (delivered_kwh, billed_kwh, max_step_err_wh, t_air_min).

    The billed energy is what the household pays for space heating: the gas the boiler burns, the district heat drawn.
    """
    root = Path(__file__).resolve().parents[1]
    doc = yaml.safe_load((root / rel_yaml).read_text(encoding="utf-8").replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"))
    if radiators:
        doc["components"]["hds_controller"].setdefault("config", {})["heating_system"] = "RADIATOR"
    work = tmp_path / f"{Path(rel_yaml).stem}_{seconds_per_timestep}_{'rad' if radiators else 'flr'}"
    work.mkdir(parents=True, exist_ok=True)
    es_path = work / Path(rel_yaml).name
    es_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    sp_path = work / "week.simulation.yaml"
    sp_path.write_text(
        yaml.safe_dump(
            {
                "start_date": "2021-01-11T00:00:00",
                "end_date": "2021-01-18T00:00:00",
                "seconds_per_timestep": seconds_per_timestep,
                "country": "DE",
                "logging_level": 2,
                "post_processing_options": ["EXPORT_ENERGY_BALANCE"],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    res_dir = work / "results"
    with CalculationScope.open(label=es_path.name, run_directory=str(res_dir)):
        sp = SimulationParametersReader.read(sp_path)
        sp.result_directory = str(res_dir)
        sim = build_energy_system(es_path, sp).simulator
        sim.run_all_timesteps()
        df = sim.results_data_frame
    hds_q = df[[c for c in df.columns if "ThermalPowerDelivered" in c][0]].to_numpy(dtype=float)
    du_wh = df[[c for c in df.columns if "ThermalEnergyIncreaseInPipeWater" in c][0]].to_numpy(dtype=float)
    is_gas = "gas_boiler_household" in rel_yaml
    gen_col = "ThermalOutputPowerSh" if is_gas else "ThermalOutputShPower"
    billed_wh = df[[c for c in df.columns if ("EnergyDemandSh" if is_gas else "DistrictHeatDrawn") in c][0]].to_numpy(dtype=float)
    gen_q = df[[c for c in df.columns if gen_col in c][0]].to_numpy(dtype=float)
    t_air = df[[c for c in df.columns if "TemperatureIndoorAir [" in c][0]].to_numpy(dtype=float)
    step_err_wh = float(np.abs(gen_q * seconds_per_timestep / 3600.0 - hds_q * seconds_per_timestep / 3600.0 - du_wh).max())
    return (
        float(hds_q.sum() * seconds_per_timestep / 3.6e6),
        float(billed_wh.sum() / 1000.0),
        step_err_wh,
        float(t_air.min()),
    )


@pytest.mark.extendedbase2
@pytest.mark.parametrize(
    ("rel_yaml", "radiators", "lowest_room_temperature_at_60_s_in_celsius"),
    [
        ("energy_systems/gas_boiler_household.energy_system.yaml", False, 19.4),
        ("energy_systems/gas_boiler_household.energy_system.yaml", True, 19.3),
        ("energy_systems/household_district_heating_building_sizer.composed.energy_system.yaml", False, 19.8),
    ],
    ids=["gas-floor", "gas-radiators", "district-heating"],
)
def test_bufferless_twins_close_per_step_at_60_900_3600s_and_agree_within_1_percent(
    tmp_path: Path, rel_yaml: str, radiators: bool, lowest_room_temperature_at_60_s_in_celsius: float
) -> None:
    """Bufferless gas-boiler and district-heating twins close per step at 60/900/3600 s and stay within 1 % of 60 s.

    The rooms stay near their 20 °C. At 60 s the gas burner keeps its 10-minute pause, in which the house gets no heat:
    the rooms cool to 19.45 °C with floor heating and to 19.35 °C with radiators. District heating has no burner, and at
    900 s and 3600 s the pause is shorter than a step, so there the rooms stay above 19.8 °C.
    """
    deliv_60, billed_60, err_60, t_min_60 = _run_bufferless_week(tmp_path, rel_yaml, 60, radiators=radiators)
    deliv_900, billed_900, err_900, t_min_900 = _run_bufferless_week(tmp_path, rel_yaml, 900, radiators=radiators)
    deliv_3600, billed_3600, err_3600, t_min_3600 = _run_bufferless_week(tmp_path, rel_yaml, 3600, radiators=radiators)
    assert max(err_60, err_900, err_3600) < 1e-6
    assert t_min_60 > lowest_room_temperature_at_60_s_in_celsius
    assert min(t_min_900, t_min_3600) > 19.8
    assert deliv_900 == pytest.approx(deliv_60, rel=0.01)
    assert deliv_3600 == pytest.approx(deliv_60, rel=0.01)
    assert billed_60 > deliv_60 * 0.9
    assert billed_900 == pytest.approx(billed_60, rel=0.01)
    assert billed_3600 == pytest.approx(billed_60, rel=0.01)


@pytest.mark.base
@pytest.mark.parametrize(("start_in_celsius", "fraction"), [(18.0, 0.4), (30.0, 0.4)], ids=["cold-start", "warm-start"])
def test_the_running_fraction_draws_the_heat_it_is_asked_for(start_in_celsius: float, fraction: float) -> None:
    """Catches a fraction whose run draws another heat from the buffer than the one it was solved for.

    Covers both solver branches: pipe water colder than the emitters' 28 °C return (Newton starts at 0) and warmer
    (Newton starts at 1).
    """
    node = PipeWaterNode.for_floor_area(121.2)
    run: Dict[str, Any] = {"t0_c": start_in_celsius, "t_in_c": 35.0, "mass_flow_kg_per_s": 0.27, "heat_delivered_w": 7900.0, "dt_s": 3600.0}
    step = node.advance_part_of_a_step(running_fraction=fraction, room_temperature_c=20.0, **run)
    draw_w = step.heat_in_j / 3600.0
    assert draw_w > 0.0
    assert node.running_fraction_for_draw(draw_w=draw_w, requested_fraction=0.5, **run) == pytest.approx(fraction, rel=1e-9)
    assert node.running_fraction_for_draw(draw_w=draw_w, requested_fraction=fraction, **run) == fraction


@pytest.mark.base
def test_a_draw_above_the_whole_step_returns_one() -> None:
    """Catches a solver that fails to saturate at 1.0 when the allowed draw exceeds the whole step's draw."""
    node = PipeWaterNode.for_floor_area(121.2)
    assert (
        node.running_fraction_for_draw(
            draw_w=20000.0, requested_fraction=0.5, t0_c=20.0, t_in_c=35.0, mass_flow_kg_per_s=0.27, heat_delivered_w=7900.0, dt_s=3600.0
        )
        == 1.0
    )


@pytest.mark.base
def test_a_step_run_in_part_stands_for_the_rest_and_closes_its_balance() -> None:
    """Catches a part-load step that forgets the heat of the standing water, or loses energy between its two parts.

    Worked out for 121.2 m² (C=889.21 kJ/K, tau=1686.2 s), 0.4 of 3600 s at 35 °C / 0.27 kg/s / 7900 W from 20 °C:
    running mean 24.3267 °C, end after 2160 s standing 21.8648 °C, mean delivered 4357.72 W, stored 1,658,230 J,
    inflow 17,346,010 J.
    """
    node = PipeWaterNode.for_floor_area(121.2)
    run: Dict[str, Any] = {
        "t0_c": 20.0, "t_in_c": 35.0, "mass_flow_kg_per_s": 0.27, "heat_delivered_w": 7900.0, "room_temperature_c": 20.0, "dt_s": 3600.0,
    }
    part = node.advance_part_of_a_step(running_fraction=0.4, **run)
    assert part.t_mean_c == pytest.approx(24.3267, abs=1e-4)
    assert part.t_end_c == pytest.approx(21.8648, abs=1e-4)
    assert part.heat_delivered_w == pytest.approx(4357.72, rel=1e-4)
    assert part.stored_change_j == pytest.approx(1_658_230.0, rel=1e-4)
    assert part.heat_in_j == pytest.approx(17_346_010.0, rel=1e-4)
    assert part.heat_in_j == pytest.approx(part.heat_delivered_w * 3600.0 + part.stored_change_j)
    assert part.stored_change_j == pytest.approx(node.heat_capacity_j_per_k * (part.t_end_c - 20.0))
    assert node.advance_part_of_a_step(running_fraction=1.0, **run) == node.step(
        t0_c=run["t0_c"], t_in_c=run["t_in_c"], mass_flow_kg_per_s=run["mass_flow_kg_per_s"], heat_delivered_w=run["heat_delivered_w"], dt_s=run["dt_s"]
    )
    standing = node.advance_part_of_a_step(running_fraction=0.0, **{**run, "t0_c": 30.0})
    assert standing == node.standing_step(t0_c=30.0, room_temperature_c=run["room_temperature_c"], dt_s=run["dt_s"])


@pytest.mark.base
def test_advance_part_of_a_step_refuses_invalid_fraction_flow_and_zero_flow_heat() -> None:
    """Catches out-of-range/non-finite fractions, flows, durations, temperatures, and nonzero heat at zero flow."""
    node = PipeWaterNode.for_floor_area(121.2)
    base: Dict[str, Any] = {
        "t0_c": 20.0, "t_in_c": 35.0, "mass_flow_kg_per_s": 0.27, "heat_delivered_w": 7900.0, "room_temperature_c": 20.0, "dt_s": 3600.0,
    }
    for bad_fraction in (-0.1, 1.1, math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError, match="running_fraction"):
            node.advance_part_of_a_step(running_fraction=bad_fraction, **base)
    for bad_flow in (-0.1, math.nan, math.inf, -math.inf):
        with pytest.raises(NegativeMassFlowError):
            node.advance_part_of_a_step(running_fraction=0.0, **{**base, "mass_flow_kg_per_s": bad_flow, "heat_delivered_w": 0.0})
    for bad_dt in (0.0, -60.0, math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError, match="dt_s"):
            node.advance_part_of_a_step(running_fraction=0.5, **{**base, "dt_s": bad_dt})
    for field in ("t0_c", "t_in_c", "room_temperature_c", "heat_delivered_w"):
        for bad in (math.nan, math.inf, -math.inf):
            with pytest.raises(ValueError):
                node.advance_part_of_a_step(running_fraction=0.5, **{**base, field: bad})
    for fraction in (0.0, 0.5, 1.0):
        with pytest.raises(ValueError, match="heat_delivered_w must be 0 W"):
            node.advance_part_of_a_step(running_fraction=fraction, **{**base, "mass_flow_kg_per_s": 0.0, "heat_delivered_w": 500.0})


@pytest.mark.base
def test_running_fraction_for_draw_converges_under_cancellation_and_steep_relaxation() -> None:
    """Catches Newton oscillation near tiny draws with cancelling terms and slow creep on steep zero-emitter steps."""
    node = PipeWaterNode.for_floor_area(121.2)
    # Near-zero draw with pipe water slightly warmer than supply (terms cancel around the root).
    cancel_args: Dict[str, Any] = {
        "draw_w": 0.002091759151296407,
        "requested_fraction": 0.4,
        "t0_c": 38.950951585160055,
        "t_in_c": 38.94686566606684,
        "mass_flow_kg_per_s": 0.0003131913054933483,
        "heat_delivered_w": 25.34026744644175,
        "dt_s": 900.0,
    }
    fraction = node.running_fraction_for_draw(**cancel_args)
    step = node.advance_part_of_a_step(
        running_fraction=fraction,
        t0_c=cancel_args["t0_c"],
        t_in_c=cancel_args["t_in_c"],
        mass_flow_kg_per_s=cancel_args["mass_flow_kg_per_s"],
        heat_delivered_w=cancel_args["heat_delivered_w"],
        room_temperature_c=20.0,
        dt_s=cancel_args["dt_s"],
    )
    assert step.heat_in_j / cancel_args["dt_s"] == pytest.approx(cancel_args["draw_w"], rel=1e-9, abs=1e-9)

    # Large relaxation exponent (a = 20) with Q = 0 W and draw just below whole-step warming draw.
    high_flow = 20.0 * node.heat_capacity_j_per_k / (Water.SPECIFIC_HEAT_J_PER_KG_K * 3600.0)
    whole_draw_w = (35.0 - 20.0) * node.heat_capacity_j_per_k / 3600.0 * (-math.expm1(-20.0))
    near_whole_w = whole_draw_w * (1.0 - 1e-8)
    steep_fraction = node.running_fraction_for_draw(
        draw_w=near_whole_w,
        requested_fraction=0.5,
        t0_c=20.0,
        t_in_c=35.0,
        mass_flow_kg_per_s=high_flow,
        heat_delivered_w=0.0,
        dt_s=3600.0,
    )
    steep_step = node.advance_part_of_a_step(
        running_fraction=steep_fraction,
        t0_c=20.0,
        t_in_c=35.0,
        mass_flow_kg_per_s=high_flow,
        heat_delivered_w=0.0,
        room_temperature_c=20.0,
        dt_s=3600.0,
    )
    assert steep_step.heat_in_j / 3600.0 == pytest.approx(near_whole_w, rel=1e-9)


@pytest.mark.base
def test_running_fraction_for_draw_refuses_invalid_inputs_and_non_convergence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches out-of-domain and non-finite arguments (including +/-inf and NaN) and silent return of an unconverged iterate."""
    node = PipeWaterNode.for_floor_area(121.2)
    base: Dict[str, Any] = {
        "draw_w": 5000.0, "requested_fraction": 0.5, "t0_c": 20.0, "t_in_c": 35.0,
        "mass_flow_kg_per_s": 0.27, "heat_delivered_w": 7900.0, "dt_s": 3600.0,
    }
    for field, bad_values, exc in (
        ("draw_w", (0.0, -100.0, math.nan, math.inf, -math.inf), ValueError),
        ("requested_fraction", (-0.1, 1.5, math.nan, math.inf, -math.inf), ValueError),
        ("mass_flow_kg_per_s", (0.0, -0.1, math.nan, math.inf, -math.inf), NegativeMassFlowError),
        ("heat_delivered_w", (-100.0, math.nan, math.inf, -math.inf), ValueError),
        ("dt_s", (0.0, -60.0, math.nan, math.inf, -math.inf), ValueError),
        ("t0_c", (math.nan, math.inf, -math.inf), ValueError),
        ("t_in_c", (math.nan, math.inf, -math.inf), ValueError),
    ):
        for bad in bad_values:
            with pytest.raises(exc):
                node.running_fraction_for_draw(**{**base, field: bad})
    monkeypatch.setattr(PipeWaterNode, "_LARGEST_NUMBER_OF_NEWTON_STEPS", 1)
    with pytest.raises(PipeWaterDrawDidNotConvergeError, match="did not converge"):
        node.running_fraction_for_draw(**base)
