"""Unit tests of how the layered hot-water tank turns a height or a span of heights into weights of its layers."""

import math

import pytest

from hisim.components.stratified_dhw_storage.layers import InvalidNumberOfLayersError, PortHeightOutOfRangeError, StratifiedLayers

pytestmark = pytest.mark.base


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


def test_interval_weights_uniform_full_tank_exact_linear_mean_and_monotonicity() -> None:
    """``interval_weights`` integrates ``read_height`` exactly and stays bounded by its endpoints on monotone profiles."""
    for n_layers in (2, 5, 10, 20):
        full_w = StratifiedLayers.interval_weights(0.0, 1.0, n_layers)
        assert len(full_w) == n_layers
        for _layer, weight in full_w:
            assert weight == pytest.approx(1.0 / n_layers, abs=1e-13)

        # On a linear profile T(h) = 15 + 40 * h, the [0.5, 0.7] mean is exact midpoint 15 + 40 * 0.60 for N >= 5.
        linear = tuple(15.0 + 40.0 * (layer - 0.5) / n_layers for layer in range(1, n_layers + 1))
        cc_w = StratifiedLayers.interval_weights(0.5, 0.7, n_layers)
        assert math.fsum(w for _, w in cc_w) == pytest.approx(1.0, abs=1e-14)
        cc_val = StratifiedLayers.weighted_temperature(linear, cc_w)
        if n_layers >= 5:
            assert cc_val == pytest.approx(15.0 + 40.0 * 0.60, abs=1e-12)
        assert StratifiedLayers.read_height(linear, 0.5) <= cc_val <= StratifiedLayers.read_height(linear, 0.7)
