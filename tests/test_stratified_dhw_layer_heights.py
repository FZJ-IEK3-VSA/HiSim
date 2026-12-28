"""Unit tests of how the layered hot-water tank turns a height or a span of heights into weights of its layers."""

import math
from typing import Any, Dict, Sequence

import pytest

from hisim.components.stratified_dhw_storage.layers import InvalidNumberOfLayersError, LayerWeights, PortHeightOutOfRangeError, StratifiedLayers

pytestmark = pytest.mark.base


def temperature_at_height(temperatures_c: Sequence[float], height_fraction: float) -> float:
    """Return the temperature the tank reads at a height, in °C."""
    weights = StratifiedLayers.height_weights(height_fraction, len(temperatures_c))
    return StratifiedLayers.weighted_temperature(temperatures_c, weights)


@pytest.mark.parametrize("number_of_layers", [1, 0, -3, 2.0, True, math.nan])
def test_a_tank_of_fewer_than_two_layers_is_refused(number_of_layers: Any) -> None:
    """One layer, none or a number that is no integer is refused, by the check itself and by every weights function."""
    with pytest.raises(InvalidNumberOfLayersError):
        StratifiedLayers.refuse_invalid_number_of_layers(number_of_layers)
    with pytest.raises(InvalidNumberOfLayersError):
        StratifiedLayers.height_weights(0.5, number_of_layers)
    with pytest.raises(InvalidNumberOfLayersError):
        StratifiedLayers.interval_weights(0.5, 0.5, number_of_layers)
    StratifiedLayers.refuse_invalid_number_of_layers(2)


@pytest.mark.parametrize(
    "weights, expected_in_celsius",
    [
        (((1, 1.0),), 20.0),
        (((4, 1.0),), 60.0),
        (((2, 0.75), (3, 0.25)), 35.0),
        (((1, 0.25), (2, 0.25), (4, 0.5)), 42.5),
    ],
)
def test_weighted_temperature_counts_each_layer_by_its_weight(weights: LayerWeights, expected_in_celsius: float) -> None:
    """One, two and three layers give the mean by their weights; layer 1 is the first temperature."""
    assert StratifiedLayers.weighted_temperature((20.0, 30.0, 50.0, 60.0), weights) == expected_in_celsius


def test_fractional_height_weights_endpoints_linear_exactness_and_continuity() -> None:
    """``height_weights`` clamps at the ends, interpolates linearly between centres and is continuous."""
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
        assert temperature_at_height(linear_temps, 0.0) == linear_temps[0]
        assert temperature_at_height(linear_temps, 1.0) == linear_temps[-1]
        for step_idx in range(101):
            h = step_idx / 100.0
            weights = StratifiedLayers.height_weights(h, n_layers)
            assert math.fsum(w for _, w in weights) == pytest.approx(1.0, abs=1e-14)
            assert all(w > 0.0 for _, w in weights)
            if 0.5 / n_layers <= h <= 1.0 - 0.5 / n_layers:
                assert temperature_at_height(linear_temps, h) == pytest.approx(15.0 + 50.0 * h, abs=1e-12)

    # Continuity sweep across layer boundaries at N = 5 on a sharp step profile (no jumps as h crosses 0.2, 0.4, ...).
    sharp_profile = (15.0, 20.0, 45.0, 58.0, 62.0)
    dh = 0.005
    prev = temperature_at_height(sharp_profile, 0.0)
    max_slope = max(abs(b - a) for a, b in zip(sharp_profile, sharp_profile[1:], strict=False)) * len(sharp_profile)
    for idx in range(1, int(round(1.0 / dh)) + 1):
        curr = temperature_at_height(sharp_profile, idx * dh)
        assert abs(curr - prev) <= max_slope * dh + 1e-11
        prev = curr

    # Out-of-range heights refused.
    for bad_h in (-1e-6, 1.0 + 1e-6, math.nan, math.inf):
        with pytest.raises(PortHeightOutOfRangeError):
            StratifiedLayers.height_weights(bad_h, 10)


@pytest.mark.parametrize(
    "low, high, expected_weight_per_layer",
    [
        # two layer heights: half a one up to the centre of layer 6, one up to the centre of layer 7, half a one beyond it
        (0.5, 0.7, {5: 1 / 16, 6: 7 / 16, 7: 7 / 16, 8: 1 / 16}),
        # between the centres of two layers: the weights of the middle, 0.60
        (0.57, 0.63, {6: 0.5, 7: 0.5}),
        # below the bottom layer's centre only that layer counts
        (0.0, 0.05, {1: 1.0}),
        # two equal ends: the weights of that height
        (0.7, 0.7, {7: 0.5, 8: 0.5}),
    ],
)
def test_interval_weights_of_ten_layers_worked_out_by_hand(low: float, high: float, expected_weight_per_layer: Dict[int, float]) -> None:
    """The layers an interval counts and how much, for ten layers."""
    assert dict(StratifiedLayers.interval_weights(low, high, 10)) == pytest.approx(expected_weight_per_layer, abs=1e-12)


@pytest.mark.parametrize("number_of_layers", [2, 5, 10, 20])
def test_interval_weights_are_the_mean_of_the_temperatures_at_every_height(number_of_layers: int) -> None:
    """The mean by the weights is the mean of many single heights, also across a sharp front, and lies between the two ends."""
    full_tank = StratifiedLayers.interval_weights(0.0, 1.0, number_of_layers)
    assert dict(full_tank) == pytest.approx(dict.fromkeys(range(1, number_of_layers + 1), 1.0 / number_of_layers), abs=1e-13)

    front = tuple(15.0 if layer <= 0.6 * number_of_layers else 60.0 + 0.1 * layer for layer in range(1, number_of_layers + 1))
    samples = 20000
    for low, high in ((0.5, 0.7), (0.0, 1.0), (0.33, 0.91)):
        weights = StratifiedLayers.interval_weights(low, high, number_of_layers)
        assert math.fsum(weight for _, weight in weights) == pytest.approx(1.0, abs=1e-14)
        mean = StratifiedLayers.weighted_temperature(front, weights)
        heights = (low + (high - low) * (sample + 0.5) / samples for sample in range(samples))
        assert mean == pytest.approx(math.fsum(temperature_at_height(front, height) for height in heights) / samples, abs=1e-5)
        assert temperature_at_height(front, low) <= mean <= temperature_at_height(front, high)


@pytest.mark.parametrize("low, high", [(0.7, 0.5), (-0.1, 0.5), (0.5, 1.1), (math.nan, 0.5), (0.5, math.nan)])
def test_an_interval_upside_down_or_outside_the_tank_is_refused(low: float, high: float) -> None:
    """An upper end below the lower one, an end outside the tank or no number is refused, not turned round."""
    with pytest.raises(PortHeightOutOfRangeError, match="interval of heights"):
        StratifiedLayers.interval_weights(low, high, 10)
