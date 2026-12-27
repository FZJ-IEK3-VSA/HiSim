"""The layered hot-water cylinder's charge-control temperature, by which a backup ends its charge inside a long step.

The backup's controller starts and stops at the upper sensor pocket. Above 600 s it also commands which fraction of the
step the backup runs, and reads for that the temperature of the zone from the backup coil's outlet to that pocket: half the
temperature at the outlet, half the mean over the zone.
These tests drive single steps of the cylinder without a house around it:

* it rises with every bit more of flow and never jumps as much as the pocket's temperature, which it never exceeds;
* it follows the configured heights for every number of layers;
* the part-load rule ends a charge on it within a few passes, without a draw and with one, and leaves the pocket at or
  above the target, so that the controller stops the backup in the next step.

``tests/test_dhw_chain_time_resolution.py`` compares the backup's energy at 60, 900 and 3600 s in whole houses, and
``tests/test_stratified_dhw_storage.py`` checks that the mixed cylinder repeats its one temperature.
"""

from __future__ import annotations

from typing import List

import pytest

from hisim.components.stratified_dhw_storage import StratifiedTankState
from hisim.part_load import PartLoadRule
from tests.hot_water_cylinder_rig import build_layered_cylinder, output_value, set_inputs, wire_inputs

pytestmark = pytest.mark.base


def test_charge_control_signal_rises_smoothly_and_stays_below_upper_pocket() -> None:
    """With more and more flow in a 900 s step, it rises steadily and stays at or below the upper pocket's temperature."""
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
        # the outlet at 0.5 lies between the layers 5 and 6: 40.5 °C; the mean from 0.5 to 0.7 is 1/16, 7/16, 7/16, 1/16 of 5 to 8
        assert cc_start == pytest.approx((40.5 + (40.0 + 7.0 * 41.0 + 7.0 * 43.0 + 46.0) / 16.0) / 2.0, abs=1e-12)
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
        (2, 0.5, 0.7, 1, 44.0),
        (5, 0.5, 0.7, 3, 30.0),
        (10, 0.5, 0.7, 5, 48.75),
        (20, 0.5, 0.7, 10, 49.375),
        (10, 0.3, 0.9, 3, 20.0 + 40.0 * 71.0 / 96.0),
        (10, 0.7, 0.7, 7, 40.0),
    ],
)
def test_charge_control_temperature_follows_the_heights_and_the_number_of_layers(
    number_of_layers: int, outlet_height: float, sensor_height: float, highest_cold_layer: int, expected_in_celsius: float
) -> None:
    """It is half the temperature at the outlet and half the mean from there to the pocket, for a sharp front and an even rise.

    The front lies above the lowest layer that counts: up to there 20 °C, above it 60 °C. For example, ten layers with the
    outlet at 0.5 read 40 °C there, and the mean up to 0.7 counts the cold layer 5 by 1/16, so it is 57.5 °C: 48.75 °C.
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
    outlet_in_celsius, sensor_in_celsius = 15.0 + 40.0 * outlet_height, 15.0 + 40.0 * sensor_height
    expected_of_the_rise = (outlet_in_celsius + (outlet_in_celsius + sensor_in_celsius) / 2.0) / 2.0
    assert storage.charge_control_temperature_in_celsius(even_rise) == pytest.approx(expected_of_the_rise, abs=1e-12)


@pytest.mark.parametrize("draw_liter", [0.0, 12.0], ids=["no_draw", "with_draw"])
def test_part_load_rule_converges_cleanly_on_stratified_charge_step_without_overshoot(draw_liter: float) -> None:
    """The part-load rule ends the charge at the target within a few passes and leaves the upper pocket at or above it."""
    storage = build_layered_cylinder(seconds_per_timestep=900, number_of_layers=10)
    stsv, fakes = wire_inputs(storage)
    storage.i_prepare_simulation()

    # Partially charged upper half approaching a 60 °C boiler charge end (70 °C supply, 0.18 kg/s full load).
    t0 = (14.0, 16.0, 20.0, 26.0, 50.0, 52.0, 54.0, 57.0, 59.0, 61.0)
    storage.state = StratifiedTankState(layer_temperatures_in_celsius=t0)
    storage.i_save_state()

    target_c = 60.0
    full_flow = 0.18
    ratio = 1.0
    converged_pass = None
    for pass_idx in range(1, 10):
        storage.i_restore_state()
        set_inputs(stsv, fakes, primary_flow_kg_per_s=ratio * full_flow, primary_temp_c=70.0, water_consumption_liter=draw_liter)
        storage.i_simulate(0, stsv, False)
        # as the controllers are wired: the pocket at the start of the step, the mean at its end
        pocket_start = output_value(stsv, storage.water_temperature_at_start_of_step_channel)
        cc_end = output_value(stsv, storage.charge_control_temperature_at_end_of_step_channel)
        cc_wo = output_value(stsv, storage.charge_control_temperature_at_end_of_step_without_heat_generator_channel)
        next_ratio = PartLoadRule.next_part_load_ratio(
            actual_ratio=ratio,
            start_temperature_in_celsius=pocket_start,
            end_temperature_in_celsius=cc_end,
            target_temperature_in_celsius=target_c,
            end_temperature_without_circuit_in_celsius=cc_wo,
        )
        if abs(next_ratio - ratio) < 1e-9:
            converged_pass = pass_idx
            break
        ratio = next_ratio

    assert converged_pass is not None and converged_pass <= 5, f"Did not converge fast enough: pass={converged_pass}"
    assert 0.0 < ratio < 1.0
    cc_end = output_value(stsv, storage.charge_control_temperature_at_end_of_step_channel)
    pocket_end = output_value(stsv, storage.water_temperature_at_end_of_step_in_celsius_channel)
    assert target_c <= cc_end <= target_c + 0.05
    # No layer is warmer than the one above, so the pocket has reached the target too and the controller stops the backup next.
    assert pocket_end >= target_c
