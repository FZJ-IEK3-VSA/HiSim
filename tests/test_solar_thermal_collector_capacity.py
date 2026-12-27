"""Tests for the flat-plate solar collector's thermal capacitance, continuous temperature state, and energy balance."""

from __future__ import annotations

import math
from typing import Dict, List, Tuple

import numpy as np
import pvlib
import pytest

from hisim import hydronics, loadtypes as lt, simulator as sim
from hisim.components import solar_thermal_system, weather
from hisim.components.solar_collector_node import FlatPlateCollectorCurve, SolarCollectorThermalNode
from hisim.config import ComponentID, SizingContext
from hisim.energy_port import EnergyPort
from hisim.subcomponents.pumps import FixedLiftPump
from tests import functions_for_testing as fft
from tests.part_load_rigs import AllInputsRig, Parameters

pytestmark = pytest.mark.base


def _preset_curve() -> FlatPlateCollectorCurve:
    """Return the flat-plate preset's efficiency curve."""
    cfg = solar_thermal_system.SolarThermalSystemConfig.preset_flat_plate("SolarThermalSystem")
    return FlatPlateCollectorCurve(
        eta_0=cfg.eta_0,
        a_1_in_watt_per_m2_per_kelvin=cfg.a_1_w_m2_k,
        a_2_in_watt_per_m2_per_kelvin_squared=cfg.a_2_w_m2_k,
    )


def _build_collector(
    seconds_per_timestep: int = 900,
    *,
    area_m2: float = 4.0,
    heat_capacity_per_area_j_per_m2_k: float = 7000.0,
    min_flow_kg_per_h_m2: float = 5.0,
) -> Tuple[solar_thermal_system.SolarThermalSystem, object, Dict[str, object]]:
    """Build a wired SolarThermalSystem on fake inputs with the given step length and parameters."""
    cfg = solar_thermal_system.SolarThermalSystemConfig.preset_flat_plate("SolarThermalSystem").resolve(
        SizingContext(number_of_apartments=1)
    )
    cfg.area_m2 = area_m2
    cfg.heat_capacity_per_area_in_joule_per_m2_kelvin = heat_capacity_per_area_j_per_m2_k
    cfg.pump_minimum_mass_flow_in_kg_per_hour_per_m2 = min_flow_kg_per_h_m2
    collector = solar_thermal_system.SolarThermalSystem(
        config=cfg, my_simulation_parameters=Parameters.one_day(seconds_per_timestep)
    )
    stsv, fakes = AllInputsRig.build(collector)
    return collector, stsv, fakes


def test_config_default_and_validation_for_collector_heat_capacity() -> None:
    """The preset defaults to an EN ISO 9806 flat-plate capacity (7 kJ/(m² K)) and refuses non-positive values."""
    cfg = solar_thermal_system.SolarThermalSystemConfig.preset_flat_plate("SolarThermalSystem")
    assert 5000.0 <= cfg.heat_capacity_per_area_in_joule_per_m2_kelvin <= 10000.0
    assert cfg.heat_capacity_per_area_in_joule_per_m2_kelvin == 7000.0

    for bad_value in (0.0, -500.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="heat_capacity_per_area_in_joule_per_m2_kelvin"):
            solar_thermal_system.SolarThermalSystemConfig(
                component_id=ComponentID("SolarThermalSystem"),
                heat_capacity_per_area_in_joule_per_m2_kelvin=bad_value,
            )

    curve = _preset_curve()
    for bad_area in (0.0, -2.0, float("nan")):
        with pytest.raises(ValueError, match="area_m2"):
            SolarCollectorThermalNode(
                curve=curve, area_m2=bad_area, heat_capacity_per_area_in_joule_per_m2_kelvin=7000.0
            )
    for bad_cap in (0.0, -1.0, float("inf")):
        with pytest.raises(ValueError, match="heat_capacity_per_area_in_joule_per_m2_kelvin"):
            SolarCollectorThermalNode(
                curve=curve, area_m2=4.0, heat_capacity_per_area_in_joule_per_m2_kelvin=bad_cap
            )


def test_thermal_node_warmup_and_cooldown_are_continuous_and_bounded() -> None:
    """Standing warm-up approaches stagnation monotonically, cool-down approaches ambient, and flowing cools smoothly."""
    curve = _preset_curve()
    node = SolarCollectorThermalNode(
        curve=curve, area_m2=4.0, heat_capacity_per_area_in_joule_per_m2_kelvin=7000.0
    )
    stagnation_c = curve.stagnation_temperature_in_celsius(
        ambient_temperature_in_celsius=20.0, irradiance_in_watt_per_m2=400.0
    )
    # Warm up from ambient over ten 60 s steps while standing
    temp_c = 20.0
    history: List[float] = [temp_c]
    for _ in range(10):
        step = node.step(
            t0_c=temp_c,
            inlet_temperature_in_celsius=45.0,
            ambient_temperature_in_celsius=20.0,
            irradiance_in_watt_per_m2=400.0,
            full_mass_flow_kg_per_s=0.0,
            requested_ratio=0.0,
            dt_s=60.0,
        )
        assert temp_c < step.t_end_c < stagnation_c
        temp_c = step.t_end_c
        history.append(temp_c)
    # Warm-up slows as collector approaches stagnation (concave)
    assert (history[2] - history[1]) < (history[1] - history[0])

    # Pump starts at 10 kg/(m² h) with 52.5 °C collector and low irradiance (stagnation ~53 °C, steady outlet ~47.2 °C):
    # collector stays above 48 °C (3 K switch-off) after 60 s instead of jumping immediately to 47.2 °C
    low_g = 155.0
    flow_10 = 10.0 * 4.0 / 3600.0
    after_one_min = node.step(
        t0_c=52.5,
        inlet_temperature_in_celsius=45.0,
        ambient_temperature_in_celsius=20.0,
        irradiance_in_watt_per_m2=low_g,
        full_mass_flow_kg_per_s=flow_10,
        requested_ratio=1.0,
        dt_s=60.0,
    )
    assert 48.0 < after_one_min.t_end_c < 52.5
    assert after_one_min.t_mean_flowing_c > 48.0

    # Nighttime cool-down approaches ambient air monotonically
    night_step = node.step(
        t0_c=50.0,
        inlet_temperature_in_celsius=45.0,
        ambient_temperature_in_celsius=5.0,
        irradiance_in_watt_per_m2=0.0,
        full_mass_flow_kg_per_s=0.0,
        requested_ratio=0.0,
        dt_s=900.0,
    )
    assert 5.0 < night_step.t_end_c < 50.0
    assert night_step.stored_change_j < 0.0


@pytest.mark.parametrize("a_2", [0.015, 0.0])
@pytest.mark.parametrize("flowing", [False, True])
def test_analytical_riccati_integration_matches_15x60s_against_1x900s(a_2: float, flowing: bool) -> None:
    """Semigroup property: 15 steps of 60 s match 1 step of 900 s to machine precision for both a_2 > 0 and a_2 = 0."""
    curve = FlatPlateCollectorCurve(
        eta_0=0.78, a_1_in_watt_per_m2_per_kelvin=3.2, a_2_in_watt_per_m2_per_kelvin_squared=a_2
    )
    node = SolarCollectorThermalNode(
        curve=curve, area_m2=4.0, heat_capacity_per_area_in_joule_per_m2_kelvin=7000.0
    )
    flow = (10.0 * 4.0 / 3600.0) if flowing else 0.0
    ratio = 1.0 if flowing else 0.0

    coarse = node.step(
        t0_c=52.0,
        inlet_temperature_in_celsius=45.0,
        ambient_temperature_in_celsius=20.0,
        irradiance_in_watt_per_m2=500.0,
        full_mass_flow_kg_per_s=flow,
        requested_ratio=ratio,
        dt_s=900.0,
    )
    coarse_heat_j = (
        hydronics.circuit_power_w(
            mass_flow_kg_per_s=coarse.effective_mass_flow_kg_per_s,
            t_supply_c=coarse.t_mean_flowing_c,
            t_return_c=45.0,
        )
        * 900.0
    )

    temp_c = 52.0
    fine_heat_j = 0.0
    fine_stored_j = 0.0
    for _ in range(15):
        sub = node.step(
            t0_c=temp_c,
            inlet_temperature_in_celsius=45.0,
            ambient_temperature_in_celsius=20.0,
            irradiance_in_watt_per_m2=500.0,
            full_mass_flow_kg_per_s=flow,
            requested_ratio=ratio,
            dt_s=60.0,
        )
        fine_heat_j += (
            hydronics.circuit_power_w(
                mass_flow_kg_per_s=sub.effective_mass_flow_kg_per_s,
                t_supply_c=sub.t_mean_flowing_c,
                t_return_c=45.0,
            )
            * 60.0
        )
        fine_stored_j += sub.stored_change_j
        temp_c = sub.t_end_c

    assert temp_c == pytest.approx(coarse.t_end_c, rel=1e-11, abs=1e-11)
    assert fine_stored_j == pytest.approx(coarse.stored_change_j, rel=1e-11, abs=1e-9)
    assert fine_heat_j == pytest.approx(coarse_heat_j, rel=1e-11, abs=1e-9)


def test_thermal_node_never_cools_the_fluid_across_edge_regimes() -> None:
    """In cooling-cloud, cold-start, and dark regimes the collector never supplies below inlet (may_cool=False)."""
    node = SolarCollectorThermalNode(
        curve=_preset_curve(), area_m2=4.0, heat_capacity_per_area_in_joule_per_m2_kelvin=7000.0
    )
    flow = 10.0 * 4.0 / 3600.0

    # Case B: hot collector (50 °C) suddenly loses sun (G=0, T_a=10 °C) over 900 s
    cloud = node.step(
        t0_c=50.0,
        inlet_temperature_in_celsius=45.0,
        ambient_temperature_in_celsius=10.0,
        irradiance_in_watt_per_m2=0.0,
        full_mass_flow_kg_per_s=flow,
        requested_ratio=1.0,
        dt_s=900.0,
    )
    assert cloud.t_mean_flowing_c > 45.0
    assert 0.0 < cloud.active_flow_fraction < 1.0
    assert cloud.t_end_c < 45.0

    # Case C: cold collector (20 °C) forced on in strong sun warms passively to 45 °C then delivers heat
    cold_start = node.step(
        t0_c=20.0,
        inlet_temperature_in_celsius=45.0,
        ambient_temperature_in_celsius=20.0,
        irradiance_in_watt_per_m2=800.0,
        full_mass_flow_kg_per_s=flow,
        requested_ratio=1.0,
        dt_s=900.0,
    )
    assert cold_start.t_mean_flowing_c > 45.0
    assert 0.0 < cold_start.active_flow_fraction < 1.0
    assert cold_start.t_end_c > 45.0

    # Case D: cold collector (20 °C) with no sun moves no water
    dark = node.step(
        t0_c=20.0,
        inlet_temperature_in_celsius=45.0,
        ambient_temperature_in_celsius=10.0,
        irradiance_in_watt_per_m2=0.0,
        full_mass_flow_kg_per_s=flow,
        requested_ratio=1.0,
        dt_s=900.0,
    )
    assert dark.effective_mass_flow_kg_per_s == 0.0
    assert dark.active_flow_fraction == 0.0
    assert dark.t_mean_flowing_c == 45.0


def test_collector_save_restore_and_energy_balance_closure_over_all_operating_regimes() -> None:
    """State save/restore isolates convergence passes, sensor reads continuous state, and energy closes to 0 residual."""
    dt_s = 900
    collector, stsv, fakes = _build_collector(seconds_per_timestep=dt_s)
    system = solar_thermal_system.SolarThermalSystem

    # Verify STORED_CHANGE energy port declaration
    assert collector.thermal_energy_increase_in_collector_channel.energy_port == EnergyPort(
        lt.EnergyRole.STORED_CHANGE, lt.EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT
    )

    def run_pass(
        timestep: int,
        *,
        ghi: float,
        dhi: float,
        air_c: float,
        inlet_c: float,
        control: float,
        ratio: float,
    ) -> Dict[str, float]:
        collector.i_restore_state()
        return AllInputsRig.step(
            collector,
            stsv,
            fakes,
            {
                system.ControlSignal: control,
                system.GlobalHorizontalIrradianceWM2: ghi,
                system.DiffuseHorizontalIrradianceWM2: dhi,
                system.TemperatureOutsideDegC: air_c,
                system.ApparentZenith: 30.0,
                system.Azimuth: 180.0,
                system.TemperatureCollectorInletDegC: inlet_c,
                system.TemperatureCollectorInletAtStartOfStepInCelsius: inlet_c,
                system.RequestedPartLoadRatio: ratio,
            },
            timestep=timestep,
        )

    # Step 0: starts at outside air (20 °C), standing warm-up; two passes must see identical start temperature
    collector.i_save_state()
    pass_a = run_pass(0, ghi=700.0, dhi=100.0, air_c=20.0, inlet_c=45.0, control=1.0, ratio=1.0)
    pass_b = run_pass(0, ghi=700.0, dhi=100.0, air_c=20.0, inlet_c=45.0, control=0.0, ratio=0.0)
    assert pass_a[system.CollectorSensorTemperatureAtStartOfStepInCelsius] == 20.0
    assert pass_b[system.CollectorSensorTemperatureAtStartOfStepInCelsius] == 20.0
    assert pass_b[system.ThermalEnergyIncreaseInCollector] > 0.0
    saved_after_step_0 = collector.state.collector_temperature_in_celsius
    assert saved_after_step_0 is not None and saved_after_step_0 > 20.0

    # Commit step 0 and run a multi-step trajectory covering warm-up, full load, part load, cloud, and night
    scenarios = [
        (1, 700.0, 100.0, 20.0, 45.0, 0.0, 0.0),  # standing warm-up
        (2, 800.0, 100.0, 20.0, 45.0, 1.0, 1.0),  # pump switches on (full load)
        (3, 800.0, 100.0, 20.0, 45.0, 1.0, 0.35),  # part-load step
        (4, 0.0, 0.0, 15.0, 45.0, 1.0, 1.0),  # sudden cloud while pump still signalled on
        (5, 0.0, 0.0, 10.0, 45.0, 0.0, 0.0),  # night cool-down
    ]
    prev_end_c = saved_after_step_0
    total_cap_wh_per_k = collector.thermal_node.heat_capacity_in_joule_per_kelvin / 3600.0
    dt_h = dt_s / 3600.0

    for step_idx, ghi, dhi, air_c, inlet_c, control, ratio in scenarios:
        collector.i_save_state()
        out = run_pass(step_idx, ghi=ghi, dhi=dhi, air_c=air_c, inlet_c=inlet_c, control=control, ratio=ratio)
        # Sensor reads continuous saved temperature from previous step
        assert out[system.CollectorSensorTemperatureAtStartOfStepInCelsius] == pytest.approx(prev_end_c, rel=1e-12)
        end_c = collector.state.collector_temperature_in_celsius
        assert end_c is not None
        assert out[system.ThermalEnergyIncreaseInCollector] == pytest.approx(
            total_cap_wh_per_k * (end_c - prev_end_c), rel=1e-12, abs=1e-12
        )
        # Exact energy balance closure: solar_in = fluid_heat + loss + stored_change
        solar_in_wh = out[system.SolarPowerOnCollector] * dt_h
        fluid_wh = out[system.ThermalEnergyOutput]
        loss_wh = out[system.CollectorHeatLoss] * dt_h
        stored_wh = out[system.ThermalEnergyIncreaseInCollector]
        assert solar_in_wh - fluid_wh - loss_wh - stored_wh == pytest.approx(0.0, abs=1e-11)
        assert out[system.ElectricityConsumptionOutput] == pytest.approx(out[system.SolarPumpHeatLoss], abs=1e-12)
        prev_end_c = end_c


def test_switch_ons_per_day_and_heat_agree_between_60s_and_900s_at_10_kg_per_m2_h() -> None:
    """With min flow 10 kg/(m² h) on a 45 °C tank (Aachen 2021), 60 s and 900 s switch-ons/day agree within 20 %."""
    cfg = solar_thermal_system.SolarThermalSystemConfig.preset_flat_plate("SolarThermalSystem")
    area_m2 = 4.0
    min_flow_kg_h_m2 = 10.0
    curve = FlatPlateCollectorCurve(
        eta_0=cfg.eta_0,
        a_1_in_watt_per_m2_per_kelvin=cfg.a_1_w_m2_k,
        a_2_in_watt_per_m2_per_kelvin_squared=cfg.a_2_w_m2_k,
    )
    node = SolarCollectorThermalNode(
        curve=curve,
        area_m2=area_m2,
        heat_capacity_per_area_in_joule_per_m2_kelvin=cfg.heat_capacity_per_area_in_joule_per_m2_kelvin,
    )
    pump = FixedLiftPump(
        target_lift_in_kelvin=cfg.pump_target_lift_in_kelvin,
        minimal_mass_flow_in_kg_per_second=min_flow_kg_h_m2 * area_m2 / 3600.0,
        maximal_mass_flow_in_kg_per_second=cfg.pump_maximum_mass_flow_in_kg_per_hour_per_m2 * area_m2 / 3600.0,
    )
    controller_cls = solar_thermal_system.SolarThermalSystemController
    collector_cls = solar_thermal_system.SolarThermalSystem

    def run_year_probe(dt_s: int) -> Tuple[float, float]:
        mysim = sim.SimulationParameters.full_year(year=2021, seconds_per_timestep=dt_s)
        w = weather.Weather(config=weather.WeatherConfig.preset_aachen("Weather"), my_simulation_parameters=mysim)
        fft.prepare_alone(w)
        ys = w.year_series
        n = mysim.timesteps
        ghi = np.asarray(ys.global_horizontal_irradiance_in_watt_per_square_meter[:n], dtype=np.float64)
        dhi = np.asarray(ys.diffuse_horizontal_irradiance_in_watt_per_square_meter[:n], dtype=np.float64)
        t_out = np.asarray(ys.temperature_outside_in_celsius[:n], dtype=np.float64)
        zen = np.asarray(ys.apparent_zenith_in_degrees[:n], dtype=np.float64)
        azi = np.asarray(ys.azimuth_in_degrees[:n], dtype=np.float64)
        with np.errstate(all="ignore"):
            dni = pvlib.irradiance.dni(ghi=ghi, dhi=dhi, zenith=zen)
            poa = pvlib.irradiance.get_total_irradiance(
                surface_tilt=cfg.tilt,
                surface_azimuth=cfg.azimuth,
                solar_zenith=zen,
                solar_azimuth=azi,
                dni=np.where(np.isnan(dni), 0.0, dni),
                ghi=ghi,
                dhi=dhi,
            )["poa_global"]

        t_in = 45.0
        t_c = float(t_out[0])
        pump_ran = False
        switch_ons = 0
        heat_j = 0.0
        for idx in range(n):
            g = float(poa[idx])
            ta = float(t_out[idx])
            pump_on = (
                controller_cls.next_state(
                    previous_state=(
                        solar_thermal_system.SolarPumpState.RUNNING
                        if pump_ran
                        else solar_thermal_system.SolarPumpState.IDLE
                    ),
                    collector_sensor_temperature_in_celsius=t_c,
                    storage_temperature_at_start_in_celsius=t_in,
                )
                is solar_thermal_system.SolarPumpState.RUNNING
            )
            if pump_on and not pump_ran:
                switch_ons += 1
            full_flow = 0.0
            if pump_on:
                op = collector_cls.collector_operating_point(
                    pump=pump,
                    curve=curve,
                    inlet_temperature_in_celsius=t_in,
                    ambient_temperature_in_celsius=ta,
                    irradiance_in_watt_per_m2=g,
                    area_m2=area_m2,
                )
                full_flow = op.mass_flow_in_kg_per_second
                if full_flow == 0.0 and t_c > t_in:
                    full_flow = pump.minimal_mass_flow_in_kg_per_second
            step = node.step(
                t0_c=t_c,
                inlet_temperature_in_celsius=t_in,
                ambient_temperature_in_celsius=ta,
                irradiance_in_watt_per_m2=g,
                full_mass_flow_kg_per_s=full_flow,
                requested_ratio=1.0 if pump_on else 0.0,
                dt_s=float(dt_s),
            )
            if step.effective_mass_flow_kg_per_s > 0.0:
                heat_j += (
                    hydronics.circuit_power_w(
                        mass_flow_kg_per_s=step.effective_mass_flow_kg_per_s,
                        t_supply_c=step.t_mean_flowing_c,
                        t_return_c=t_in,
                    )
                    * dt_s
                )
            t_c = step.t_end_c
            pump_ran = step.active_flow_fraction > 0.0
        return switch_ons / 365.0, heat_j / hydronics.UnitConversion.JOULES_PER_KILOWATT_HOUR

    sw60, q60 = run_year_probe(60)
    sw900, q900 = run_year_probe(900)
    assert math.isfinite(sw60) and sw60 > 0.5
    assert sw900 == pytest.approx(sw60, rel=0.20)
    assert q900 == pytest.approx(q60, rel=0.01)
