"""Unit tests for the analytical bufferless pipe-water node (``hisim.subcomponents.pipe_water_node``)."""

from __future__ import annotations

import math

from pathlib import Path
from typing import Tuple

import numpy as np
import pytest
import yaml

from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system
from hisim.hydronics import NegativeMassFlowError, Water
from hisim.subcomponents.pipe_water_node import PipeWaterNode


@pytest.mark.base
def test_pipe_water_heat_capacity_matches_16mm_pipe_geometry() -> None:
    """121.2 m² of floor area at 8.8 m/m² of 16 mm inner-diameter pipe holds ~0.89 MJ/K of water."""
    heat_capacity = PipeWaterNode.heat_capacity_in_joule_per_kelvin(121.2)
    expected = (math.pi / 4.0) * (0.016**2) * (8.8 * 121.2) * Water.DENSITY_KG_PER_M3 * Water.SPECIFIC_HEAT_J_PER_KG_K
    assert heat_capacity == pytest.approx(expected, rel=1e-15)
    assert 8.8e5 < heat_capacity < 9.0e5


@pytest.mark.base
@pytest.mark.parametrize("dt_s", [60.0, 900.0, 3600.0, 86400.0])
def test_pipe_water_node_closes_energy_balance_and_stays_bounded_at_every_timestep(dt_s: float) -> None:
    """Generator inflow minus emitter delivery equals pipe-water stored change identically, with no overshoot at 3600 s."""
    c_pipe = PipeWaterNode.heat_capacity_in_joule_per_kelvin(121.2)
    t0_c = 21.0
    t_in_c = 35.0
    m_kg_s = 0.27
    q_del_w = 7900.0
    t_inf_c = t_in_c - q_del_w / (m_kg_s * Water.SPECIFIC_HEAT_J_PER_KG_K)

    step = PipeWaterNode.step(
        t0_c=t0_c,
        t_in_c=t_in_c,
        mass_flow_kg_per_s=m_kg_s,
        heat_delivered_w=q_del_w,
        dt_s=dt_s,
        heat_capacity_j_per_k=c_pipe,
    )

    assert step.heat_in_j - q_del_w * dt_s == pytest.approx(step.stored_change_j, rel=1e-12, abs=1e-9)
    assert min(t0_c, t_inf_c) <= step.t_mean_c <= max(t0_c, t_inf_c)
    assert min(t0_c, t_inf_c) <= step.t_end_c <= max(t0_c, t_inf_c)
    assert step.stored_change_j == pytest.approx(c_pipe * (step.t_end_c - t0_c), rel=1e-12)


@pytest.mark.base
def test_pipe_water_node_with_zero_flow_holds_temperature_and_books_zero_inflow() -> None:
    """With no flow and no delivery, standing pipe water keeps its start temperature and zero stored change."""
    c_pipe = PipeWaterNode.heat_capacity_in_joule_per_kelvin(121.2)
    step = PipeWaterNode.step(
        t0_c=26.5,
        t_in_c=35.0,
        mass_flow_kg_per_s=0.0,
        heat_delivered_w=0.0,
        dt_s=900.0,
        heat_capacity_j_per_k=c_pipe,
    )
    assert step.t_mean_c == 26.5
    assert step.t_end_c == 26.5
    assert step.heat_in_j == 0.0
    assert step.stored_change_j == 0.0


@pytest.mark.base
def test_pipe_water_node_cooling_closes_with_negative_delivered_heat() -> None:
    """Negative delivered heat (cooling) warms the water toward T_in + |Q_del|/(m c) and closes energy identically."""
    c_pipe = PipeWaterNode.heat_capacity_in_joule_per_kelvin(121.2)
    dt_s = 900.0
    q_del_w = -2000.0
    step = PipeWaterNode.step(
        t0_c=20.0,
        t_in_c=16.0,
        mass_flow_kg_per_s=0.27,
        heat_delivered_w=q_del_w,
        dt_s=dt_s,
        heat_capacity_j_per_k=c_pipe,
    )
    assert step.heat_in_j - q_del_w * dt_s == pytest.approx(step.stored_change_j, rel=1e-12, abs=1e-9)
    assert step.t_end_c < 20.0


@pytest.mark.base
def test_pipe_water_node_refuses_negative_mass_flow_and_non_positive_floor_area() -> None:
    """Invalid inputs raise explicit errors."""
    with pytest.raises(NegativeMassFlowError):
        PipeWaterNode.step(t0_c=21.0, t_in_c=35.0, mass_flow_kg_per_s=-0.1, heat_delivered_w=0.0, dt_s=900.0, heat_capacity_j_per_k=8.9e5)
    with pytest.raises(ValueError, match="floor_area_in_m2"):
        PipeWaterNode.heat_capacity_in_joule_per_kelvin(0.0)


def _run_bufferless_week(
    tmp_path: Path, rel_yaml: str, seconds_per_timestep: int, *, radiators: bool = False
) -> Tuple[float, float, float, float]:
    """Run one January week of a bufferless twin and return (delivered_kwh, gen_kwh, max_step_err_wh, t_air_min)."""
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
    gen_col = "ThermalOutputPowerSh" if "gas_boiler_household" in rel_yaml else "ThermalOutputShPower"
    gen_q = df[[c for c in df.columns if gen_col in c][0]].to_numpy(dtype=float)
    t_air = df[[c for c in df.columns if "TemperatureIndoorAir [" in c][0]].to_numpy(dtype=float)
    step_err_wh = float(np.abs(gen_q * seconds_per_timestep / 3600.0 - hds_q * seconds_per_timestep / 3600.0 - du_wh).max())
    return (
        float(hds_q.sum() * seconds_per_timestep / 3.6e6),
        float(gen_q.sum() * seconds_per_timestep / 3.6e6),
        step_err_wh,
        float(t_air.min()),
    )


@pytest.mark.extendedbase2
@pytest.mark.parametrize(
    ("rel_yaml", "radiators"),
    [
        ("energy_systems/gas_boiler_household.energy_system.yaml", False),
        ("energy_systems/gas_boiler_household.energy_system.yaml", True),
        ("energy_systems/household_district_heating_building_sizer.composed.energy_system.yaml", False),
    ],
    ids=["gas-floor", "gas-radiators", "district-heating"],
)
def test_bufferless_twins_close_per_step_at_60_900_3600s_and_agree_within_1_percent(
    tmp_path: Path, rel_yaml: str, radiators: bool
) -> None:
    """Bufferless gas-boiler and district-heating twins close per step at 60/900/3600 s and stay within 1 % of 60 s."""
    deliv_60, _, err_60, t_min_60 = _run_bufferless_week(tmp_path, rel_yaml, 60, radiators=radiators)
    deliv_900, _, err_900, t_min_900 = _run_bufferless_week(tmp_path, rel_yaml, 900, radiators=radiators)
    deliv_3600, _, err_3600, t_min_3600 = _run_bufferless_week(tmp_path, rel_yaml, 3600, radiators=radiators)
    assert max(err_60, err_900, err_3600) < 1e-6
    assert min(t_min_60, t_min_900, t_min_3600) > 19.5
    assert deliv_900 == pytest.approx(deliv_60, rel=0.01)
    assert deliv_3600 == pytest.approx(deliv_60, rel=0.01)
