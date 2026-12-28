"""The boiler's burner: the power a control signal commands and the efficiency it burns at."""

import pytest

from hisim.components.generic_boiler_burner import BurnerModulation, CombustionEfficiencyCurve

pytestmark = pytest.mark.base


@pytest.mark.parametrize(
    ("control_signal", "expected_power_in_watt"),
    [(0.0, 2000.0), (0.05, 2000.0), (0.1, 2000.0), (0.5, 10000.0), (1.0, 20000.0)],
)
def test_the_burner_never_runs_below_its_minimal_power(control_signal: float, expected_power_in_watt: float) -> None:
    """A burner commanded below its band would burn less than it can modulate down to."""
    burner = BurnerModulation(
        minimal_power_in_watt=2000.0,
        maximal_power_in_watt=20000.0,
        efficiency_curve=CombustionEfficiencyCurve(
            efficiency_at_full_load=0.877, efficiency_at_part_load=0.978, condensing_gain_per_kelvin=0.0030
        ),
    )
    assert burner.commanded_power_in_watt(control_signal=control_signal) == expected_power_in_watt


@pytest.mark.parametrize(
    ("burner_power_in_watt", "return_temperature_in_celsius", "expected_efficiency"),
    [
        (20000.0, 60.0, 0.877),
        (6000.0, 30.0, 0.978),
        # below 30 % load the 30 % value
        (2000.0, 30.0, 0.978),
        # half load on a 40 °C return, between the two test points
        (10000.0, 40.0, 0.877 + 0.011 * 0.5 / 0.7 + 0.0030 * 20.0),
    ],
)
def test_the_burner_reads_its_efficiency_off_the_curve_at_its_load_ratio(
    burner_power_in_watt: float, return_temperature_in_celsius: float, expected_efficiency: float
) -> None:
    """A burner that passed its power instead of its load ratio to the curve would bill a wrong fuel for the same heat."""
    burner = BurnerModulation(
        minimal_power_in_watt=2000.0,
        maximal_power_in_watt=20000.0,
        efficiency_curve=CombustionEfficiencyCurve(
            efficiency_at_full_load=0.877, efficiency_at_part_load=0.978, condensing_gain_per_kelvin=0.0030
        ),
    )
    efficiency = burner.efficiency_at(
        burner_power_in_watt=burner_power_in_watt, return_temperature_in_celsius=return_temperature_in_celsius
    )
    assert efficiency == pytest.approx(expected_efficiency, rel=1e-12)
    assert burner.heat_power_in_watt(
        burner_power_in_watt=burner_power_in_watt, return_temperature_in_celsius=return_temperature_in_celsius
    ) == pytest.approx(burner_power_in_watt * expected_efficiency, rel=1e-12)


def test_a_burner_with_a_single_power_burns_at_its_full_load_efficiency() -> None:
    """A band of one power runs at full load; the old law divided by the band's width there."""
    burner = BurnerModulation(
        minimal_power_in_watt=10000.0,
        maximal_power_in_watt=10000.0,
        efficiency_curve=CombustionEfficiencyCurve(
            efficiency_at_full_load=0.92, efficiency_at_part_load=0.92
        ),
    )
    assert burner.efficiency_at(burner_power_in_watt=10000.0, return_temperature_in_celsius=50.0) == pytest.approx(0.92, rel=1e-12)
