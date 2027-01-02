"""The pipe water of the heat distribution system: standing, starting, and giving heat back to a colder buffer."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, ClassVar, Dict, Mapping, Tuple

import numpy as np
import pytest
import yaml

from hisim.calculation_scope import CalculationScope
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.heat_distribution_system.pipe_water_node import PipeWaterNode, PipeWaterStep
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system
from hisim.hydronics import UnitConversion, Water
from tests.test_heat_distribution_mixing import NonPumpingRig
from tests.test_heat_distribution_pump import HdsRig


class BufferlessHouses:
    """The two houses without a buffer whose runs are tested here."""

    #: Their energy-system files, and the names of their test cases.
    FILES: ClassVar[Tuple[str, ...]] = (
        "energy_systems/household_district_heating_building_sizer.composed.energy_system.yaml",
        "energy_systems/gas_boiler_household.energy_system.yaml",
    )
    IDS: ClassVar[Tuple[str, ...]] = ("district-heating", "gas-boiler")


@pytest.mark.base
def test_standing_conductance_and_time_constant_of_a_reference_house() -> None:
    """Catches a wrong pipe or screed geometry: 121.2 m² give 527.3 W/K, and the water of every house cools with 1686 s.

    Worked out by hand: 1066.56 m of 18 mm pipe have 60.31 m² of surface; 40 mm of screed at 1.4 W/(m K) and a film of
    5.8 W/(m² K) on 121.2 m² of floor resist with 0.000474 + 0.001423 = 0.001896 K/W. The geometry itself is an estimate; no measurement is
    compared here.
    """
    node = PipeWaterNode.for_floor_area(121.2)
    assert node.standing_conductance_w_per_k == pytest.approx(527.3, rel=1e-4)
    assert node.heat_capacity_j_per_k == pytest.approx(889_207.0, rel=1e-6)
    small = PipeWaterNode.for_floor_area(80.0)
    assert small.heat_capacity_j_per_k / small.standing_conductance_w_per_k == pytest.approx(1686.2, rel=1e-4)


@pytest.mark.base
@pytest.mark.parametrize("dt_s", [60.0, 900.0, 3600.0, 43200.0])
def test_standing_step_decays_monotonically_and_closes_energy_balance(dt_s: float) -> None:
    """Standing warm pipe water decays monotonically toward room temperature with exact Delta E_pipe + Q_del == 0."""
    node = PipeWaterNode.for_floor_area(121.2)
    t0_c = 34.0
    t_room_c = 20.0
    step = node.standing_step(t0_c=t0_c, room_temperature_c=t_room_c, dt_s=dt_s)
    assert step.heat_in_j == 0.0
    assert t_room_c < step.t_end_c < step.t_mean_c < t0_c
    assert step.heat_delivered_w > 0.0
    assert step.stored_change_j < 0.0
    assert step.stored_change_j + step.heat_delivered_w * dt_s == pytest.approx(0.0, abs=1e-9)
    assert step.stored_change_j == pytest.approx(node.heat_capacity_j_per_k * (step.t_end_c - t0_c), rel=1e-12)
    # the exact solution, written out: the distance to the room falls by exp(-dt / tau), and the mean loses UA (T_mean - T_room)
    assert step.t_end_c == pytest.approx(t_room_c + 14.0 * math.exp(-dt_s / 1686.185), rel=1e-6)
    assert step.t_mean_c == pytest.approx(t_room_c + step.heat_delivered_w / node.standing_conductance_w_per_k, rel=1e-12)


@pytest.mark.base
def test_standing_decay_is_step_length_invariant_between_60s_900s_and_3600s() -> None:
    """Sub-stepping 15 x 60 s equals one 900 s step, and 4 x 900 s equals one 3600 s step, in temperature and energy."""
    node = PipeWaterNode.for_floor_area(121.2)
    t_room_c = 20.0

    def integrate(n_steps: int, dt_s: float) -> Tuple[float, float]:
        t = 35.0
        total_j = 0.0
        for _ in range(n_steps):
            res = node.standing_step(t0_c=t, room_temperature_c=t_room_c, dt_s=dt_s)
            t = res.t_end_c
            total_j += res.heat_delivered_w * dt_s
        return t, total_j

    t_60, e_60 = integrate(15, 60.0)
    t_900, e_900 = integrate(1, 900.0)
    assert t_60 == pytest.approx(t_900, rel=1e-12)
    assert e_60 == pytest.approx(e_900, rel=1e-12)

    t_4x900, e_4x900 = integrate(4, 900.0)
    t_3600, e_3600 = integrate(1, 3600.0)
    assert t_4x900 == pytest.approx(t_3600, rel=1e-12)
    assert e_4x900 == pytest.approx(e_3600, rel=1e-12)


@pytest.mark.base
def test_standing_step_respects_allow_cooling() -> None:
    """Heating-only circuits never absorb heat from a warmer room; cooling-enabled circuits warm cold pipe water."""
    node = PipeWaterNode.for_floor_area(121.2)
    heating_only = node.standing_step(t0_c=19.0, room_temperature_c=24.0, dt_s=900.0, allow_cooling=False)
    assert heating_only.t_end_c == 19.0
    assert heating_only.heat_delivered_w == 0.0
    assert heating_only.stored_change_j == 0.0

    cooling_enabled = node.standing_step(t0_c=17.0, room_temperature_c=24.0, dt_s=900.0, allow_cooling=True)
    assert 17.0 < cooling_enabled.t_mean_c < cooling_enabled.t_end_c < 24.0
    assert cooling_enabled.heat_delivered_w < 0.0
    assert cooling_enabled.stored_change_j + cooling_enabled.heat_delivered_w * 900.0 == pytest.approx(0.0, abs=1e-9)


@pytest.mark.base
@pytest.mark.parametrize(("conductance_w_per_k", "room_temperature_c"), [(0.0, 20.0), (527.3, 26.5)], ids=["no-conductance", "room-as-warm"])
@pytest.mark.parametrize("allow_cooling", [True, False])
def test_standing_water_without_an_exchange_keeps_its_temperature(conductance_w_per_k: float, room_temperature_c: float, allow_cooling: bool) -> None:
    """Catches standing water that changes although nothing carries its heat away: 26.5 °C stay 26.5 °C and no heat is booked."""
    node = PipeWaterNode(heat_capacity_j_per_k=889_207.0, standing_conductance_w_per_k=conductance_w_per_k)
    step = node.standing_step(t0_c=26.5, room_temperature_c=room_temperature_c, dt_s=900.0, allow_cooling=allow_cooling)
    assert step == PipeWaterStep(t_mean_c=26.5, t_end_c=26.5, stored_change_j=0.0, heat_in_j=0.0, heat_delivered_w=0.0)


@pytest.mark.base
def test_the_circuit_emits_stored_pipe_heat_monotonically_while_pump_stands_and_closes_balance() -> None:
    """After heating warms the pipe water, shutting the valve emits decaying heat through ThermalPowerDelivered."""
    rig = HdsRig(seconds_per_timestep=900)
    # Warm the pipe water above room temperature with a heating step.
    warm = rig.step(valve_state=1, supply_in_celsius=35.0, room_in_celsius=20.0).outputs
    assert warm[HeatDistribution.WaterMassFlowHDS] > 0.0
    assert rig.hds.state.pipe_water_temperature_in_celsius > 25.0

    prev_t = rig.hds.state.pipe_water_temperature_in_celsius
    prev_q = math.inf
    for _ in range(12):
        step = rig.step(valve_state=0, supply_in_celsius=35.0, room_in_celsius=20.0).outputs
        assert step[HeatDistribution.WaterMassFlowHDS] == 0.0
        q_w = step[HeatDistribution.ThermalPowerDelivered]
        assert 0.0 < q_w < prev_q
        assert step[HeatDistribution.HeatDeliveredInWatt] == pytest.approx(q_w)
        assert step[HeatDistribution.HeatDrawnForCoolingInWatt] == 0.0
        du_wh = step[HeatDistribution.ThermalEnergyIncreaseInPipeWater]
        assert du_wh + q_w * 900.0 / UnitConversion.JOULES_PER_WATT_HOUR == pytest.approx(0.0, abs=1e-9)
        t_now = rig.hds.state.pipe_water_temperature_in_celsius
        assert 20.0 < t_now < prev_t
        prev_t = t_now
        prev_q = q_w

    # After 12 x 900 s (3 hours ≈ 6.4 time constants), pipe water has decayed most of the way to 20 °C.
    assert prev_t < 20.5


@pytest.mark.base
def test_a_circuit_without_its_own_pump_decays_when_generator_flow_stops() -> None:
    """A circuit whose generator stops pumping also emits standing pipe heat and closes per step."""
    rig = NonPumpingRig()
    rig.step(supply_in_celsius=35.0, flow_in_kg_per_second=0.27, timestep=0)
    t_after_heat = rig.hds.state.pipe_water_temperature_in_celsius
    assert t_after_heat > 25.0

    stand = rig.step(supply_in_celsius=35.0, flow_in_kg_per_second=0.0, timestep=1)
    assert stand[HeatDistribution.WaterMassFlowHDS] == 0.0
    q_w = stand[HeatDistribution.ThermalPowerDelivered]
    assert q_w > 0.0
    assert stand[HeatDistribution.ThermalEnergyIncreaseInPipeWater] == pytest.approx(-q_w * 900.0 / 3600.0, abs=1e-9)
    assert 20.0 < rig.hds.state.pipe_water_temperature_in_celsius < t_after_heat


@pytest.mark.base
@pytest.mark.parametrize("cooling_enabled", [True, False])
def test_cold_standing_pipe_water_takes_heat_from_the_room_only_where_cooling_is_enabled(cooling_enabled: bool) -> None:
    """Catches a circuit that ignores its cooling setting while its pump stands: the pipe water of 21 °C stands in a room of 24 °C."""
    rig = HdsRig(cooling_enabled=cooling_enabled)
    stand = rig.step(valve_state=0, supply_in_celsius=35.0, room_in_celsius=24.0).outputs
    drawn_w = stand[HeatDistribution.HeatDrawnForCoolingInWatt]
    assert stand[HeatDistribution.WaterMassFlowHDS] == stand[HeatDistribution.HeatDeliveredInWatt] == 0.0
    assert stand[HeatDistribution.ThermalPowerDelivered] == -drawn_w
    assert stand[HeatDistribution.ThermalEnergyIncreaseInPipeWater] == pytest.approx(drawn_w * 900.0 / 3600.0)
    assert (527.3 * 2.0 < drawn_w < 527.3 * 3.0) if cooling_enabled else drawn_w == 0.0


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_the_first_step_after_a_long_standstill_warms_the_pipe_water(seconds_per_timestep: int) -> None:
    """Catches a pump start whose heat for the cold pipe water is missing in what the buffer or generator books.

    After a day of standstill at 60 s or 900 s steps the pipe water has the room's 20 °C. The first step brings heat
    for the rooms and for the pipe water; the pipe water's share falls from step to step.
    """
    rig = HdsRig(seconds_per_timestep=seconds_per_timestep)
    for _ in range(86400 // seconds_per_timestep):
        rig.step(valve_state=0, supply_in_celsius=35.0, room_in_celsius=20.0)
    assert rig.hds.state.pipe_water_temperature_in_celsius == pytest.approx(20.0, abs=1e-9)
    stored_in_watt = []
    for _ in range(3):
        outputs = rig.step(valve_state=1, supply_in_celsius=35.0, room_in_celsius=20.0).outputs
        stored_in_watt.append(outputs[HeatDistribution.ThermalEnergyIncreaseInPipeWater] * 3600.0 / seconds_per_timestep)
        assert heat_brought_in_watt(outputs) == pytest.approx(outputs[HeatDistribution.ThermalPowerDelivered] + stored_in_watt[-1])
    assert stored_in_watt[0] > stored_in_watt[1] > stored_in_watt[2] > 0.0


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_a_pump_start_on_a_colder_buffer_gives_back_only_the_pipe_water_s_heat(seconds_per_timestep: int) -> None:
    """Catches a pump start that loses the heat the pipe water gives back, or takes heat from the rooms for it.

    After a warm evening in June the pipe water stands at 18.96 °C and the buffer, which lost heat to its surroundings, at
    18.45 °C; the room is at 19.11 °C. The pump starts before the buffer is charged: heat flows from the pipe water into
    the buffer, none from the room. With the buffer charged to 28.84 °C the next step heats again.
    """
    rig = HdsRig(seconds_per_timestep=seconds_per_timestep)
    rig.hds.state.pipe_water_temperature_in_celsius = 18.958
    rig.hds.i_save_state()
    start = rig.step(valve_state=1, supply_in_celsius=18.449, room_in_celsius=19.106).outputs
    brought_in_watt = heat_brought_in_watt(start)
    assert brought_in_watt < 0.0
    assert start[HeatDistribution.ThermalPowerDelivered] == start[HeatDistribution.HeatDrawnForCoolingInWatt] == 0.0
    stored_in_watt = start[HeatDistribution.ThermalEnergyIncreaseInPipeWater] * 3600.0 / seconds_per_timestep
    assert brought_in_watt == pytest.approx(stored_in_watt)
    assert 18.449 < rig.hds.state.pipe_water_temperature_in_celsius < 18.958
    charged = rig.step(valve_state=1, supply_in_celsius=28.838, room_in_celsius=19.106).outputs
    assert heat_brought_in_watt(charged) > charged[HeatDistribution.ThermalPowerDelivered] > 0.0


def heat_brought_in_watt(outputs: Mapping[str, float]) -> float:
    """Return the heat the buffer or generator books on the circuit in a step, ``m c (T_in - T_ret)``, in W."""
    drop_in_kelvin = outputs[HeatDistribution.WaterTemperatureInlet] - outputs[HeatDistribution.WaterTemperatureOutput]
    return outputs[HeatDistribution.WaterMassFlowHDS] * Water.SPECIFIC_HEAT_J_PER_KG_K * drop_in_kelvin


def run_twin_over_window(
    tmp_path: Path, rel_yaml: str, seconds_per_timestep: int, start_date: str, end_date: str
) -> Dict[str, Any]:
    """Run a twin with the predefined occupancy over a window and return balance, convergence and standing-heat metrics."""
    root = Path(__file__).resolve().parents[1]
    doc = yaml.safe_load((root / rel_yaml).read_text(encoding="utf-8").replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"))
    work = tmp_path / f"{Path(rel_yaml).stem}_{seconds_per_timestep}_{start_date[:10]}"
    work.mkdir(parents=True, exist_ok=True)
    es_path = work / Path(rel_yaml).name
    es_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    sp_path = work / "window.simulation.yaml"
    sp_path.write_text(
        yaml.safe_dump(
            {
                "start_date": start_date,
                "end_date": end_date,
                "seconds_per_timestep": seconds_per_timestep,
                "country": "DE",
                "logging_level": 5,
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
        built = build_energy_system(es_path, sp)
        sim = built.simulator
        sim.run_all_timesteps()
        df = sim.results_data_frame
        passes = np.array(sim.pass_counts, dtype=int)
    report = json.loads((res_dir / "balance_report.json").read_text(encoding="utf-8"))
    m = df[[c for c in df.columns if "WaterMassFlowHDS" in c][0]].to_numpy(dtype=float)
    q = df[[c for c in df.columns if "ThermalPowerDelivered" in c and ("HeatDistribution" in c or "hds" in c)][0]].to_numpy(dtype=float)
    t_pipe = df[[c for c in df.columns if "WaterTemperatureAtStartOfStep" in c and ("HeatDistribution" in c or "hds" in c)][0]].to_numpy(dtype=float)
    q_cool = df[[c for c in df.columns if "HeatDrawnForCoolingInWatt" in c and ("HeatDistribution" in c or "hds" in c)][0]].to_numpy(dtype=float)
    standing = m == 0.0
    return {
        "verdict": report["verdict"],
        "failing_steps": sum(c["failing_steps"] for c in report["components"]),
        "loop_faults": len(report["loop_faults"]),
        "undeclared": report["undeclared"],
        "forced_steps": int((passes > sim.FORCED_CONVERGENCE_AFTER_PASSES + 2).sum()),
        "max_passes": int(passes.max()),
        "delivered_kwh": float(q.sum() * seconds_per_timestep / 3.6e6),
        "standing_kwh": float(q[standing].sum() * seconds_per_timestep / 3.6e6),
        "standing_steps": int(standing.sum()),
        "cooling_max_w": float(q_cool.max()),
        "t_pipe_range_standing": float(t_pipe[standing].max() - t_pipe[standing].min()) if standing.any() else 0.0,
    }


@pytest.mark.base
@pytest.mark.parametrize("rel_yaml", BufferlessHouses.FILES, ids=BufferlessHouses.IDS)
def test_shoulder_season_standing_convection_closes_balance_and_agrees_across_60s_900s_and_3600s(
    tmp_path: Path, rel_yaml: str
) -> None:
    """In the shoulder season standing water emits heat, decays without freezing, stays stable and gives the 60 s heat within 1 %."""
    res_60, res_900, res_3600 = (
        run_twin_over_window(tmp_path, rel_yaml, seconds, "2021-04-15T00:00:00", "2021-04-18T00:00:00") for seconds in (60, 900, 3600)
    )

    for res in (res_60, res_900, res_3600):
        assert res["verdict"] == "closes"
        assert res["failing_steps"] == 0
        assert res["loop_faults"] == 0
        assert not res["undeclared"]
        assert res["standing_steps"] > 0
        assert res["standing_kwh"] > 0.05
        assert res["t_pipe_range_standing"] > 0.5
        assert res["cooling_max_w"] == 0.0

        # the valve does not flip between the passes of a step
        assert res["forced_steps"] == 0
        assert res["delivered_kwh"] == pytest.approx(res_60["delivered_kwh"], rel=0.01)


@pytest.mark.base
@pytest.mark.parametrize("rel_yaml", BufferlessHouses.FILES, ids=BufferlessHouses.IDS)
def test_the_start_of_the_heating_season_settles_with_one_forced_step(tmp_path: Path, rel_yaml: str) -> None:
    """Catches a valve that flips when the heating season opens on 18 September, after a week without heating.

    In that step the valve and the generator at its power limit need 21 or 22 passes to agree; no other step is forced.
    """
    res = run_twin_over_window(tmp_path, rel_yaml, 900, "2021-09-10T00:00:00", "2021-09-20T00:00:00")
    assert res["verdict"] == "closes" and res["failing_steps"] == 0 and res["loop_faults"] == 0
    assert res["standing_kwh"] > 0.0 and res["cooling_max_w"] == 0.0
    assert res["forced_steps"] <= 1 and res["max_passes"] <= 25
