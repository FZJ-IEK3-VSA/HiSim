"""Regression tests for cooling through the heat distribution circuit (bead hisim-6irf).

Verifies that:
1. By default (``cooling_enabled=False``), the distribution pump stops outside the heating season and moves 0 W all July.
2. Cooling delivery is size-limited by EN 442-2 (falls smoothly to 0 W as water approaches room temperature and never
   exceeds flow capacity).
3. With ``cooling_enabled=True``, the continuous PI cooling valve is iteration-safe and cools steadily in July at 60 s
   without step-to-step on/off alternation.
"""

from __future__ import annotations

from pathlib import Path
from typing import Tuple

import numpy as np
import pytest
import yaml

from hisim import loadtypes as lt
from hisim.calculation_scope import CalculationScope
from hisim.components.heat_distribution_system import HeatDistribution, HeatDistributionController, HeatDistributionControllerConfig
from hisim.components.heat_distribution_system.heat_distribution_system import EmitterLaw
from hisim.config import ComponentID
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system
from hisim.hydronics import Water
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.emitters import EmitterDesign
from tests.part_load_rigs import AllInputsRig


@pytest.mark.base
def test_en442_cooling_delivery_is_size_limited_and_smooth_to_zero() -> None:
    """Water 2 K below room delivers a small size-limited power; at or above room delivers 0 W; never exceeds m c dT."""
    law = EmitterLaw(
        emitter_design_load_in_watt=8500.0,
        emitter_design=EmitterDesign.at(
            heat_distribution_system_type=lt.HeatDistributionSystemType.FLOORHEATING,
            maximal_supply_temperature_in_celsius=35.0,
            maximal_return_temperature_in_celsius=28.0,
        ),
    )
    mass_flow = 0.29

    small = HeatDistribution.exchange_with_the_building(
        emitter_law=law,
        supply_temperature_in_celsius=25.0,
        room_temperature_in_celsius=27.0,
        mass_flow_in_kg_per_second=mass_flow,
        is_heating=False,
    )
    flow_capacity_w = mass_flow * Water.SPECIFIC_HEAT_J_PER_KG_K * (27.0 - 25.0)
    assert -flow_capacity_w < small.thermal_power_delivered_in_watt < -500.0
    assert small.thermal_power_delivered_in_watt > -1500.0
    assert 25.0 < small.return_temperature_in_celsius < 27.0

    for supply_c in (27.0, 29.0):
        zero = HeatDistribution.exchange_with_the_building(
            emitter_law=law,
            supply_temperature_in_celsius=supply_c,
            room_temperature_in_celsius=27.0,
            mass_flow_in_kg_per_second=mass_flow,
            is_heating=False,
        )
        assert zero.thermal_power_delivered_in_watt == 0.0
        assert zero.return_temperature_in_celsius == supply_c


@pytest.mark.base
def test_cooling_pi_controller_ramps_smoothly_and_is_iteration_safe() -> None:
    """Repeated and restored passes agree, and rising room temperature ramps cooling opening monotonically without chatter."""
    config = HeatDistributionControllerConfig(
        component_id=ComponentID("HDSCtrl"),
        heating_system=lt.HeatDistributionSystemType.FLOORHEATING,
        emitter_design_supply_class=lt.DesignSupplyClass.LOW_TEMPERATURE,
        heating_load_of_building_in_watt=7700.0,
        set_heating_temperature_for_building_in_celsius=20.0,
        emitter_design_load_in_watt=8500.0,
        cooling_enabled=True,
    )
    controller = HeatDistributionController(SimulationParameters.one_day_only(2021, 60), config)
    stsv, fakes = AllInputsRig.build(controller)

    openings = []
    states = []
    for step_idx, room_c in enumerate((23.5, 24.2, 24.6, 25.0, 25.5, 26.2)):
        inputs = {
            HeatDistributionController.TemperatureIndoorAir: room_c,
            HeatDistributionController.TemperatureIndoorAirAtStartOfStepInCelsius: room_c,
            HeatDistributionController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
            HeatDistributionController.EffectiveSetCoolingTemperatureInCelsius: 25.0,
            HeatDistributionController.HeatingSeason: 0.0,
        }
        controller.i_restore_state()
        for _ in range(10):
            settled = AllInputsRig.step(controller, stsv, fakes, inputs, timestep=step_idx)
        repeated = AllInputsRig.step(controller, stsv, fakes, inputs, timestep=step_idx)
        forced = AllInputsRig.step(controller, stsv, fakes, inputs, timestep=step_idx, force_convergence=True)
        assert repeated[HeatDistributionController.State] == settled[HeatDistributionController.State]
        assert repeated[HeatDistributionController.ValveOpening] == pytest.approx(settled[HeatDistributionController.ValveOpening])
        assert forced[HeatDistributionController.State] == settled[HeatDistributionController.State]
        assert forced[HeatDistributionController.ValveOpening] == pytest.approx(settled[HeatDistributionController.ValveOpening])
        controller.i_save_state()
        states.append(int(settled[HeatDistributionController.State]))
        openings.append(float(settled[HeatDistributionController.ValveOpening]))

    assert states == [0, -1, -1, -1, -1, -1]
    assert openings[0] == 0.0
    assert openings[-1] == 1.0
    assert all(b >= a for a, b in zip(openings[:-1], openings[1:], strict=True))


def _run_july_week(
    tmp_path: Path, *, cooling_enabled: bool
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Run July 1-8 2021 at 60 s on household_heatpump_building_sizer and return (index, q_del, m_hds, state, t_air, pipe_du_wh)."""
    root = Path(__file__).resolve().parents[1]
    rel = "energy_systems/household_heatpump_building_sizer.composed.energy_system.yaml"
    doc = yaml.safe_load((root / rel).read_text(encoding="utf-8").replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"))
    if cooling_enabled:
        doc["components"]["HeatDistributionController"].setdefault("config", {})["cooling_enabled"] = True
        doc["components"]["Building"].setdefault("config", {})["enable_opening_windows"] = False
        doc["components"].pop("WindowController", None)
        building_inputs = doc["components"]["Building"].get("inputs") or []
        doc["components"]["Building"]["inputs"] = [item for item in building_inputs if item != "WindowController"]
    work = tmp_path / f"july_cooling_{cooling_enabled}"
    work.mkdir(parents=True, exist_ok=True)
    es_path = work / Path(rel).name
    es_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    sp_path = work / "july.simulation.yaml"
    sp_path.write_text(
        yaml.safe_dump(
            {
                "start_date": "2021-07-01T00:00:00",
                "end_date": "2021-07-08T00:00:00",
                "seconds_per_timestep": 60,
                "country": "DE",
                "logging_level": 2,
                "post_processing_options": ["EXPORT_ENERGY_BALANCE"],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    res_dir = work / "results"
    with CalculationScope.open(label=work.name, run_directory=str(res_dir)):
        sp = SimulationParametersReader.read(sp_path)
        sp.result_directory = str(res_dir)
        sim = build_energy_system(es_path, sp).simulator
        sim.run_all_timesteps()
        df = sim.results_data_frame
    return (
        df.index.to_numpy(),
        df[[c for c in df.columns if "HeatDistributionSystem - ThermalPowerDelivered" in c][0]].to_numpy(dtype=float),
        df[[c for c in df.columns if "HeatDistributionSystem - WaterMassFlowHDS" in c][0]].to_numpy(dtype=float),
        df[[c for c in df.columns if "HeatDistributionController - State" in c][0]].to_numpy(dtype=float),
        df[[c for c in df.columns if "Building - TemperatureIndoorAir [" in c][0]].to_numpy(dtype=float),
        df[[c for c in df.columns if "HeatDistributionSystem - ThermalEnergyIncreaseInPipeWater" in c][0]].to_numpy(dtype=float),
    )


@pytest.mark.extendedbase2
def test_july_week_at_60s_stops_pump_by_default_and_cools_steadily_when_enabled(tmp_path: Path) -> None:
    """Default cooling_enabled=False moves no water and takes no heat from the rooms all July; cooling_enabled=True cools steadily.

    Without cooling the only heat is that of the pipe water, which starts the run at 21 °C, in nights with a colder room:
    every watt delivered equals minus the pipe water's stored change (about 72.55 Wh over the week).
    """
    _, q_off, m_off, s_off, _, du_off = _run_july_week(tmp_path, cooling_enabled=False)
    assert np.all(q_off >= 0.0)
    assert np.allclose(q_off / 60.0, -du_off, rtol=0.0, atol=1e-9)
    assert q_off.sum() / 60.0 == pytest.approx(72.55, abs=0.5)
    assert np.all(m_off == 0.0)
    assert np.all(s_off == 0.0)

    timestamps, q_on, _, s_on, t_air_on, _ = _run_july_week(tmp_path, cooling_enabled=True)
    cooling_state = s_on == -1
    state_flips_per_day = float(np.sum(cooling_state[1:] != cooling_state[:-1])) / 7.0
    assert state_flips_per_day <= 10.0

    # The exact afternoon window from hisim-6irf (2021-07-04 17:00-17:10) cools continuously without minute-to-minute jumps.
    window = (timestamps >= np.datetime64("2021-07-04T17:00:00")) & (timestamps <= np.datetime64("2021-07-04T17:10:00"))
    assert np.all(q_on[window] < -50.0)
    assert float(np.abs(np.diff(t_air_on[window])).max()) < 0.1
