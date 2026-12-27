"""The layered hot-water cylinder's charge-control temperature, by which a backup ends its charge inside a long step.

The backup's controller starts and stops at the upper sensor pocket. Above 600 s it also commands which fraction of the
step the backup runs, and reads for that the mean temperature from the height of the backup coil's outlet to that pocket.
These tests drive single steps of the cylinder without a house around it:

* the mean rises with every bit more of flow, its largest jump is smaller than the largest one of the pocket's
  temperature, and it never exceeds that temperature;
* it follows the configured heights for every number of layers;
* a boiler and its controller, wired by their default connections, end a charge on it before the simulator would force
  the step, without a draw and with one, and leave the pocket a few kelvin above the target, so that the controller stops
  the boiler in the next step.

``tests/test_dhw_chain_time_resolution.py`` compares the backup's energy at 60, 900 and 3600 s in whole houses, and
``tests/test_stratified_dhw_storage.py`` checks that the mixed cylinder repeats its one temperature.
"""

from __future__ import annotations

from typing import List, Tuple

import pytest

from hisim.component import Component
from hisim.components.stratified_dhw_storage import StratifiedTankState
from hisim.simulator import Simulator
from tests.hot_water_cylinder_rig import build_layered_cylinder, output_value, set_inputs, wire_inputs
from tests.part_load_rigs import BoilerControllerRig, BoilerRig

pytestmark = pytest.mark.base


def test_charge_control_signal_rises_smoothly_and_stays_below_upper_pocket() -> None:
    """With more and more flow in a 900 s step, the mean rises steadily and stays at or below the upper pocket's temperature."""
    storage = build_layered_cylinder(
        seconds_per_timestep=900,
        number_of_layers=10,
        primary_coil_outlet_height_as_fraction_of_height=0.5,
        upper_sensor_height_as_fraction_of_height=0.7,
    )
    stsv, fakes = wire_inputs(storage)
    storage.i_prepare_simulation()

    # Sharp stratified front: cold lower half, a lukewarm upper half of different temperatures charged with 65 °C at 21 flows between none and all.
    t0 = (15.0, 15.0, 15.0, 15.0, 40.0, 41.0, 43.0, 46.0, 46.0, 46.0)
    storage.state = StratifiedTankState(layer_temperatures_in_celsius=t0)
    storage.i_save_state()

    ratios = [0.05 * k for k in range(21)]
    cc_end_values: List[float] = []
    pocket_end_values: List[float] = []
    for ratio in ratios:
        storage.i_restore_state()
        set_inputs(stsv, fakes, primary_flow_kg_per_s=ratio * 0.37, primary_temp_c=65.0)
        storage.i_simulate(0, stsv, False)
        cc_start = output_value(stsv, storage.charge_control_temperature_at_start_of_step_channel)
        cc_end = output_value(stsv, storage.charge_control_temperature_at_end_of_step_channel)
        pocket_end = output_value(stsv, storage.water_temperature_at_end_of_step_in_celsius_channel)
        # the mean from 0.5 to 0.7 is 1/16, 7/16, 7/16 and 1/16 of the layers 5 to 8
        assert cc_start == pytest.approx((40.0 + 7.0 * 41.0 + 7.0 * 43.0 + 46.0) / 16.0, abs=1e-12)
        assert cc_end <= pocket_end + 1e-12
        cc_end_values.append(cc_end)
        pocket_end_values.append(pocket_end)

    # Strictly monotone rise with part-load ratio.
    assert all(b > a for a, b in zip(cc_end_values[:-1], cc_end_values[1:], strict=True))
    # Averaging over the primary-coil-outlet-to-pocket zone smooths the front crossing: peak per-step jump is smaller
    # than on the single-layer upper pocket.
    max_cc_jump = max(b - a for a, b in zip(cc_end_values[:-1], cc_end_values[1:], strict=True))
    max_pocket_jump = max(b - a for a, b in zip(pocket_end_values[:-1], pocket_end_values[1:], strict=True))
    assert max_cc_jump < max_pocket_jump


@pytest.mark.parametrize(
    "number_of_layers, outlet_height, sensor_height, highest_cold_layer, expected_in_celsius",
    [
        (2, 0.5, 0.7, 1, 48.0),
        (5, 0.5, 0.7, 3, 40.0),
        (10, 0.5, 0.7, 5, 57.5),
        (20, 0.5, 0.7, 10, 58.75),
        (10, 0.3, 0.9, 3, 20.0 + 40.0 * 47.0 / 48.0),
        (10, 0.6, 0.7, 6, 55.0),
        (10, 0.7, 0.7, 7, 40.0),
    ],
)
def test_charge_control_temperature_follows_the_heights_and_the_number_of_layers(
    number_of_layers: int, outlet_height: float, sensor_height: float, highest_cold_layer: int, expected_in_celsius: float
) -> None:
    """It is the mean from the outlet to the pocket, for a sharp front and an even rise.

    The front lies above the lowest layer that counts: up to there 20 °C, above it 60 °C. For example, the mean from 0.5 to
    0.7 of a tank of ten layers counts the cold layer 5 by 1/16, so it is 57.5 °C.
    """
    storage = build_layered_cylinder(
        number_of_layers=number_of_layers,
        primary_coil_outlet_height_as_fraction_of_height=outlet_height,
        upper_sensor_height_as_fraction_of_height=sensor_height,
    )
    weights = storage.charge_control_weights
    assert sum(weight for _, weight in weights) == pytest.approx(1.0, abs=1e-13)
    assert all(weight > 0.0 for _, weight in weights)
    assert weights[0][0] == highest_cold_layer
    front = tuple(20.0 if layer <= highest_cold_layer else 60.0 for layer in range(1, number_of_layers + 1))
    assert storage.charge_control_temperature_in_celsius(front) == pytest.approx(expected_in_celsius, abs=1e-12)
    # 15 °C at the bottom and 55 °C at the top, the same rise everywhere
    even_rise = tuple(15.0 + 40.0 * (layer - 0.5) / number_of_layers for layer in range(1, number_of_layers + 1))
    expected_of_the_rise = 15.0 + 40.0 * (outlet_height + sensor_height) / 2.0
    assert storage.charge_control_temperature_in_celsius(even_rise) == pytest.approx(expected_of_the_rise, abs=1e-12)


@pytest.mark.parametrize("draw_liter", [0.0, 6.0], ids=["no_draw", "with_draw"])
def test_a_boiler_ends_its_charge_inside_a_long_step(draw_liter: float) -> None:
    """The controller settles on a part of the 900 s step that ends the mean at 60 °C, and does not fire in the next step.

    The upper pocket then lies above 60 °C, by less than 5 K. A part-load control wired to the pocket itself does not
    settle before the simulator forces the step.
    """
    storage = build_layered_cylinder(seconds_per_timestep=900, number_of_layers=10)
    boiler, _, _ = BoilerRig.build(900)
    controller, _, _ = BoilerControllerRig.build(900)
    storage.connect_only_predefined_connections(boiler)
    boiler.connect_only_predefined_connections(storage, controller)
    controller.connect_only_predefined_connections(storage, boiler)
    # the order in which the simulator evaluates them
    components: Tuple[Component, ...] = (controller, boiler, storage)
    stsv, fakes = wire_inputs(*components)
    # A buffer warmer than its set temperature, so that only the hot water asks for the boiler; 15 °C around the tank.
    for name, fake in fakes.items():
        stsv.set_output_value(fake, 0.0 if "MassFlow" in name else 15.0)
    for name in (
        "WaterTemperatureInputFromWaterStorage",
        "WaterTemperatureAtEndOfStepFromWaterStorageInCelsius",
        "WaterTemperatureAtEndOfStepWithoutBoilerFromWaterStorageInCelsius",
    ):
        stsv.set_output_value(fakes[name], 60.0)
    stsv.set_output_value(fakes["HeatingSeason"], 1.0)
    stsv.set_output_value(fakes["WaterConsumption"], draw_liter)
    # The pocket, layer 7, is below the 50 °C at which the controller starts a charge.
    storage.state = StratifiedTankState(layer_temperatures_in_celsius=(14.0, 16.0, 20.0, 26.0, 42.0, 45.0, 47.0, 49.0, 50.0, 51.0))
    for component in components:
        component.i_prepare_simulation()

    actual_ratios: List[float] = []
    mean_ends_in_celsius: List[float] = []
    pocket_ends_in_celsius: List[float] = []
    # From the 100th step, when the pause a boiler keeps at the start of a run is over.
    for timestep in (100, 101):
        for component in components:
            component.i_save_state()
        for _ in range(Simulator.FORCED_CONVERGENCE_AFTER_PASSES + 2):
            previous_pass = stsv.clone()
            for component in components:
                component.i_restore_state()
                component.i_simulate(timestep, stsv, False)
            if stsv.is_close_enough_to_previous(previous_pass):
                break
        else:
            pytest.fail(f"Step {timestep} did not settle in the passes before the simulator forces it.")
        actual_ratios.append(output_value(stsv, boiler.dhw_part_load_command.actual_ratio_channel))
        mean_ends_in_celsius.append(output_value(stsv, storage.charge_control_temperature_at_end_of_step_channel))
        pocket_ends_in_celsius.append(output_value(stsv, storage.water_temperature_at_end_of_step_in_celsius_channel))

    assert 0.0 < actual_ratios[0] < 1.0
    assert 60.0 <= mean_ends_in_celsius[0] <= 60.05
    assert 60.0 < pocket_ends_in_celsius[0] < 65.0
    assert actual_ratios[1] == 0.0
