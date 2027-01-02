"""Tests for the flat-plate solar collector's thermal capacitance, continuous temperature state, and energy balance."""

from __future__ import annotations

from typing import ClassVar, Dict, List, Tuple

import pytest

from hisim import hydronics, loadtypes as lt, simulator as sim
from hisim.components import solar_thermal_system, weather
from hisim.components.solar_thermal_system.solar_collector_node import FlatPlateCollectorCurve, SolarCollectorThermalNode
from hisim.config import ComponentID, SizingContext
from hisim.contracts.energy_ports import EnergyPort
from tests import functions_for_testing as fft
from tests.part_load_rigs import AllInputsRig, Parameters, SolarControllerRig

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
    """The preset's capacity lies in the 5 to 10 kJ/(m² K) of flat-plate collectors; non-positive values are refused."""
    cfg = solar_thermal_system.SolarThermalSystemConfig.preset_flat_plate("SolarThermalSystem")
    assert 5000.0 <= cfg.heat_capacity_per_area_in_joule_per_m2_kelvin <= 10000.0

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


class SteppedCollector:
    """The collector node's balance integrated in small steps, written without the node's closed solution."""

    #: The collector's heat capacity per m², J/(m² K).
    CAPACITY_IN_JOULE_PER_M2_KELVIN: ClassVar[float] = 7000.0

    #: The number of midpoint steps one simulation step is divided into.
    STEPS: ClassVar[int] = 20000

    @classmethod
    def end_temperature_and_heat(
        cls, *, a_2: float, t0_c: float, inlet_c: float, air_c: float, sun_w_per_m2: float, flow_kg_per_s_m2: float, ratio: float, dt_s: float
    ) -> Tuple[float, float]:
        """Return the temperature at the end of a step in °C and the heat to the water in J/m².

        The water moves in the first ``ratio`` of the step, and only while the collector is warmer than the inlet.
        """

        def warming_in_kelvin_per_second(t_c: float, flow: float) -> float:
            mean_above_air = ((inlet_c + t_c) / 2.0 if flow > 0.0 else t_c) - air_c
            to_water = flow * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * (t_c - inlet_c)
            gain = 0.78 * sun_w_per_m2 - 3.2 * mean_above_air - a_2 * mean_above_air**2 - to_water
            return gain / cls.CAPACITY_IN_JOULE_PER_M2_KELVIN

        t_c, heat_j_per_m2, small_s = t0_c, 0.0, dt_s / cls.STEPS
        for index in range(cls.STEPS):
            flow = flow_kg_per_s_m2 if index < ratio * cls.STEPS and t_c > inlet_c else 0.0
            middle_c = t_c + warming_in_kelvin_per_second(t_c, flow) * small_s / 2.0
            t_c += warming_in_kelvin_per_second(middle_c, flow) * small_s
            heat_j_per_m2 += flow * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * (middle_c - inlet_c) * small_s
        return t_c, heat_j_per_m2


@pytest.mark.parametrize("a_2", [0.015, 0.0])
@pytest.mark.parametrize(
    ("t0_c", "inlet_c", "air_c", "sun_w_per_m2", "ratio"),
    [
        pytest.param(20.0, 45.0, 10.0, 700.0, 0.0, id="stands and warms"),
        pytest.param(65.0, 45.0, 20.0, 800.0, 1.0, id="runs the whole step"),
        pytest.param(110.0, 45.0, 20.0, 800.0, 0.25, id="runs a quarter from a hot start, then stands"),
        pytest.param(20.0, 45.0, 20.0, 800.0, 1.0, id="waits until it is as warm as the inlet"),
        pytest.param(25.0, 45.0, 20.0, 800.0, 0.2, id="is still colder than the inlet when the command ends"),
        pytest.param(60.0, 45.0, -10.0, 0.0, 1.0, id="cools to the inlet without sun and stops"),
        pytest.param(60.0, 45.0, -10.0, 100.0, 0.1, id="cools, but the command ends first"),
        pytest.param(30.0, 45.0, -10.0, 100.0, 1.0, id="never reaches the inlet"),
    ],
)
def test_the_closed_solution_matches_an_integration_in_small_steps(
    a_2: float, t0_c: float, inlet_c: float, air_c: float, sun_w_per_m2: float, ratio: float
) -> None:
    """End temperature and heat of a 900 s step agree with 20,000 small steps, in every order of waiting, flow and rest."""
    flow_kg_per_s_m2, dt_s, area_m2 = 10.0 / 3600.0, 900.0, 4.0
    node = SolarCollectorThermalNode(
        curve=FlatPlateCollectorCurve(eta_0=0.78, a_1_in_watt_per_m2_per_kelvin=3.2, a_2_in_watt_per_m2_per_kelvin_squared=a_2),
        area_m2=area_m2,
        heat_capacity_per_area_in_joule_per_m2_kelvin=SteppedCollector.CAPACITY_IN_JOULE_PER_M2_KELVIN,
    )
    step = node.step(
        t0_c=t0_c,
        inlet_temperature_in_celsius=inlet_c,
        ambient_temperature_in_celsius=air_c,
        irradiance_in_watt_per_m2=sun_w_per_m2,
        full_mass_flow_kg_per_s=flow_kg_per_s_m2 * area_m2,
        requested_ratio=ratio,
        dt_s=dt_s,
    )
    end_c, heat_j_per_m2 = SteppedCollector.end_temperature_and_heat(
        a_2=a_2, t0_c=t0_c, inlet_c=inlet_c, air_c=air_c, sun_w_per_m2=sun_w_per_m2, flow_kg_per_s_m2=flow_kg_per_s_m2, ratio=ratio, dt_s=dt_s
    )
    heat_j = hydronics.circuit_power_w(
        mass_flow_kg_per_s=step.effective_mass_flow_kg_per_s, t_supply_c=step.t_mean_flowing_c, t_return_c=inlet_c
    ) * dt_s
    assert step.t_end_c == pytest.approx(end_c, abs=0.01)
    assert heat_j / area_m2 == pytest.approx(heat_j_per_m2, abs=50.0)
    assert step.stored_change_j == pytest.approx(node.heat_capacity_in_joule_per_kelvin * (step.t_end_c - t0_c))


def test_thermal_node_never_cools_the_fluid_across_edge_regimes() -> None:
    """In cooling-cloud, cold-start, and dark regimes the collector never supplies below inlet (may_cool=False)."""
    node = SolarCollectorThermalNode(
        curve=_preset_curve(), area_m2=4.0, heat_capacity_per_area_in_joule_per_m2_kelvin=7000.0
    )
    flow = 10.0 * 4.0 / 3600.0

    # hot collector (50 °C) suddenly loses sun (G=0, T_a=10 °C) over 900 s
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

    # cold collector (20 °C) forced on in strong sun warms passively to 45 °C then delivers heat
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

    # cold collector (20 °C) with no sun moves no water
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

    # a pass starts again from the saved temperature, not from what the pass before it computed
    assert collector.state != collector.previous_state
    collector.i_restore_state()
    assert collector.state == collector.previous_state


class SolarSpring:
    """The preset collector and its pump controller on a tank held at 45 °C, from 1 April 2021 on in Aachen's weather."""

    #: The day of the year the run starts on, counted from 0.
    FIRST_DAY: ClassVar[int] = 90

    #: The length of the run, in days.
    DAYS: ClassVar[int] = 45

    #: The tank's temperature, °C.
    TANK_IN_CELSIUS: ClassVar[float] = 45.0

    @classmethod
    def switch_ons_and_heat_in_kilowatt_hour(cls, seconds_per_timestep: int, *, min_flow_kg_per_h_m2: float) -> Tuple[int, float]:
        """Return how often the pump starts and the heat the collector delivers, one pass of both components per step."""
        system = solar_thermal_system.SolarThermalSystem
        controller_class = solar_thermal_system.SolarThermalSystemController
        parameters = sim.SimulationParameters.full_year(year=2021, seconds_per_timestep=seconds_per_timestep)
        my_weather = weather.Weather(config=weather.WeatherConfig.preset_aachen("Weather"), my_simulation_parameters=parameters)
        fft.prepare_alone(my_weather)
        series = my_weather.year_series
        collector, stsv, fakes = _build_collector(seconds_per_timestep, min_flow_kg_per_h_m2=min_flow_kg_per_h_m2)
        controller, controller_stsv, controller_fakes = SolarControllerRig.build(seconds_per_timestep)
        steps_per_day = 86400 // seconds_per_timestep
        first = cls.FIRST_DAY * steps_per_day
        sensor_c = float(series.temperature_outside_in_celsius[first])
        switch_ons, heat_wh, pump_ran = 0, 0.0, False
        for timestep in range(first, first + cls.DAYS * steps_per_day):
            controller.i_save_state()
            collector.i_save_state()
            command = AllInputsRig.step(
                controller,
                controller_stsv,
                controller_fakes,
                SolarControllerRig.values(start_c=cls.TANK_IN_CELSIUS, collector_above_storage_in_kelvin=sensor_c - cls.TANK_IN_CELSIUS),
                timestep=timestep,
            )
            outputs = AllInputsRig.step(
                collector,
                stsv,
                fakes,
                {
                    system.ControlSignal: command[controller_class.ControlSignalToSolarThermalSystem],
                    system.RequestedPartLoadRatio: command[controller_class.RequestedPartLoadRatio],
                    system.GlobalHorizontalIrradianceWM2: series.global_horizontal_irradiance_in_watt_per_square_meter[timestep],
                    system.DiffuseHorizontalIrradianceWM2: series.diffuse_horizontal_irradiance_in_watt_per_square_meter[timestep],
                    system.TemperatureOutsideDegC: series.temperature_outside_in_celsius[timestep],
                    system.ApparentZenith: series.apparent_zenith_in_degrees[timestep],
                    system.Azimuth: series.azimuth_in_degrees[timestep],
                    system.TemperatureCollectorInletDegC: cls.TANK_IN_CELSIUS,
                },
                timestep=timestep,
            )
            assert collector.state.collector_temperature_in_celsius is not None
            sensor_c = collector.state.collector_temperature_in_celsius
            pump_runs = outputs[system.WaterMassFlowOutput] > 0.0
            switch_ons += pump_runs and not pump_ran
            pump_ran = pump_runs
            heat_wh += outputs[system.ThermalEnergyOutput]
        return switch_ons, heat_wh / 1000.0


def test_the_pump_starts_as_often_and_the_heat_agrees_at_60_s_and_900_s() -> None:
    """At a minimum flow of 10 kg/(m² h) the pump starts within 20 % as often at 900 s as at 60 s, with 1 % the same heat.

    The lift at that flow is smaller than the switch-off difference. A collector without a heat capacity would then
    switch its pump on and off every other minute at 60 s, several times as often as at 900 s.
    """
    fine_switch_ons, fine_heat_kwh = SolarSpring.switch_ons_and_heat_in_kilowatt_hour(60, min_flow_kg_per_h_m2=10.0)
    coarse_switch_ons, coarse_heat_kwh = SolarSpring.switch_ons_and_heat_in_kilowatt_hour(900, min_flow_kg_per_h_m2=10.0)
    assert SolarSpring.DAYS / 2 < fine_switch_ons < 2 * SolarSpring.DAYS
    assert coarse_switch_ons == pytest.approx(fine_switch_ons, rel=0.20)
    assert coarse_heat_kwh == pytest.approx(fine_heat_kwh, rel=0.01)
