"""Direct tests of the flow-weighted fluid-loop statistics, on arrays of a few steps.

A loop's result columns are its mass flow in kg/s and its supply and return temperatures in °C. The numbers below are
hand-computed: the weighted means are sums of mass flow times temperature over the flowing steps, the weighted 99th
percentile interpolates the sorted supply at a cumulative weight fraction of 0.99, and the plain time average keeps
the idle steps. Each test catches a statistic that would let idle water weight a temperature, count a stopped pump or
round its result before the report writes it.
"""

import numpy as np
import pytest

from hisim.postprocessing.energy_balance.statistics import LoopStatistics

pytestmark = pytest.mark.base


def test_the_flow_threshold_is_strict_and_the_mask_decides_every_statistic() -> None:
    """A step at exactly 1e-9 kg/s and a negative flow are stopped; only a larger flow carries water."""
    mass_flow = np.array([0.0, 1e-9, 1e-9 + 1e-12, -0.1], dtype=float)
    assert LoopStatistics.FLOW_THRESHOLD_IN_KG_PER_SECOND == 1e-9
    assert LoopStatistics.flowing_steps(mass_flow).tolist() == [False, False, True, False]
    assert LoopStatistics.steps_with_flow(mass_flow) == 1


def test_no_flow_gives_zero_steps_and_no_temperature_statistic() -> None:
    """An unused loop has no water temperature; a plain mean of its idle column would invent one."""
    mass_flow = np.array([0.0, 1e-9, -0.1], dtype=float)
    supply = np.array([10.0, 20.0, 30.0], dtype=float)
    returned = np.array([5.0, 10.0, 15.0], dtype=float)
    assert LoopStatistics.steps_with_flow(mass_flow) == 0
    assert LoopStatistics.hours_with_flow(mass_flow, 900.0) == 0.0
    assert LoopStatistics.flow_weighted_mean_in_celsius(temperature_in_celsius=supply, mass_flow_in_kg_per_second=mass_flow) is None
    assert LoopStatistics.supply_mean_flow_weighted_in_celsius(supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=mass_flow) is None
    assert LoopStatistics.return_mean_flow_weighted_in_celsius(return_temperature_in_celsius=returned, mass_flow_in_kg_per_second=mass_flow) is None
    assert LoopStatistics.supply_p99_flow_weighted_in_celsius(supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=mass_flow) is None
    assert LoopStatistics.supply_mean_time_average_in_celsius(supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=mass_flow) is None
    assert LoopStatistics.hours_above_design_supply(
        supply_temperature_in_celsius=supply,
        mass_flow_in_kg_per_second=mass_flow,
        design_supply_limit_in_celsius=20.0,
        seconds_per_timestep=900.0,
    ) == 0.0


def test_one_flowing_step_returns_its_own_temperatures() -> None:
    """With one step of flow, every supply statistic and the weighted return mean are that step's values."""
    mass_flow = np.array([0.2], dtype=float)
    supply = np.array([42.0], dtype=float)
    returned = np.array([30.0], dtype=float)
    assert LoopStatistics.steps_with_flow(mass_flow) == 1
    assert LoopStatistics.supply_mean_flow_weighted_in_celsius(supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=mass_flow) == 42.0
    assert LoopStatistics.return_mean_flow_weighted_in_celsius(return_temperature_in_celsius=returned, mass_flow_in_kg_per_second=mass_flow) == 30.0
    assert LoopStatistics.supply_p99_flow_weighted_in_celsius(supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=mass_flow) == 42.0
    assert LoopStatistics.supply_mean_time_average_in_celsius(supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=mass_flow) == 42.0


@pytest.mark.parametrize(("seconds_per_timestep", "hours"), [(60.0, 0.05), (900.0, 0.75)])
def test_hours_with_flow_scale_three_steps_by_the_step_length(seconds_per_timestep: float, hours: float) -> None:
    """Three flowing steps are 0.05 h at 60 s and 0.75 h at 900 s; a dropped conversion would show minutes."""
    mass_flow = np.array([0.1, 0.2, 0.0, 0.3, 0.0], dtype=float)
    assert LoopStatistics.hours_with_flow(mass_flow, seconds_per_timestep) == pytest.approx(hours)


def test_unequal_weights_give_the_hand_computed_means() -> None:
    """The idle step's 20 °C stays out of the weighted mean, and 0.1, 0.3 and 0.2 kg/s weight the other three."""
    mass_flow = np.array([0.1, 0.3, 0.0, 0.2], dtype=float)
    supply = np.array([30.0, 50.0, 20.0, 40.0], dtype=float)
    returned = np.array([25.0, 40.0, 10.0, 35.0], dtype=float)
    assert LoopStatistics.steps_with_flow(mass_flow) == 3
    assert LoopStatistics.flow_weighted_mean_in_celsius(temperature_in_celsius=supply, mass_flow_in_kg_per_second=mass_flow) == pytest.approx(26.0 / 0.6)
    assert LoopStatistics.supply_mean_flow_weighted_in_celsius(supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=mass_flow) == pytest.approx(26.0 / 0.6)
    assert LoopStatistics.return_mean_flow_weighted_in_celsius(return_temperature_in_celsius=returned, mass_flow_in_kg_per_second=mass_flow) == pytest.approx(21.5 / 0.6)


def test_the_plain_time_average_keeps_the_idle_steps() -> None:
    """A loop that flows once at 60 °C has a weighted mean of 60 °C but a time average of 80/3 °C."""
    mass_flow = np.array([0.0, 0.1, 0.0], dtype=float)
    supply = np.array([10.0, 60.0, 10.0], dtype=float)
    assert LoopStatistics.supply_mean_flow_weighted_in_celsius(supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=mass_flow) == pytest.approx(60.0)
    assert LoopStatistics.supply_mean_time_average_in_celsius(supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=mass_flow) == pytest.approx(80.0 / 3.0)


def test_equal_weights_make_the_weighted_p99_the_documented_inverse_cdf() -> None:
    """Five equally weighted supplies have cumulative fractions 0.2 to 1.0, whose 0.99 interpolation is 49.5 °C."""
    mass_flow = np.array([0.2, 0.2, 0.2, 0.2, 0.2], dtype=float)
    supply = np.array([10.0, 20.0, 30.0, 40.0, 50.0], dtype=float)
    assert LoopStatistics.SUPPLY_QUANTILE == 0.99
    plain_inverse_cdf = np.interp(0.99, np.arange(1, 6) / 5, np.sort(supply))
    assert plain_inverse_cdf == pytest.approx(49.5)
    weighted = LoopStatistics.supply_p99_flow_weighted_in_celsius(
        supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=mass_flow
    )
    assert weighted == pytest.approx(plain_inverse_cdf)


def test_unequal_weights_make_the_weighted_p99_the_hand_computed_interpolation() -> None:
    """Sorted supplies 20, 40, 60 °C with weights 1, 2, 7 reach 0.99 at 40 + (0.99-0.3)/0.7 * 20 °C."""
    mass_flow = np.array([7.0, 1.0, 2.0], dtype=float)
    supply = np.array([60.0, 20.0, 40.0], dtype=float)
    expected = 40.0 + (0.99 - 0.3) / (1.0 - 0.3) * 20.0
    assert LoopStatistics.supply_p99_flow_weighted_in_celsius(supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=mass_flow) == pytest.approx(expected)


@pytest.mark.parametrize(("seconds_per_timestep", "hours"), [(60.0, 2.0 / 60.0), (900.0, 0.5)])
def test_hours_above_design_supply_count_only_flowing_steps_strictly_above_the_limit(seconds_per_timestep: float, hours: float) -> None:
    """Two steps are hot with flow, one sits exactly at the limit, one is hot but idle, and one is cold with flow.

    Two flowing steps above and one below make the count asymmetric: a reversed comparison would give one step, a
    comparison that counts the limit itself three.
    """
    mass_flow = np.array([0.1, 0.2, 0.0, 0.3, 0.4], dtype=float)
    supply = np.array([36.0, 35.0, 40.0, 0.0, 37.0], dtype=float)
    assert LoopStatistics.hours_above_design_supply(
        supply_temperature_in_celsius=supply,
        mass_flow_in_kg_per_second=mass_flow,
        design_supply_limit_in_celsius=35.0,
        seconds_per_timestep=seconds_per_timestep,
    ) == pytest.approx(hours)


def test_heating_and_cooling_steps_are_separated_without_blending() -> None:
    """A reversible loop with 35 °C heating water and 18 °C cooling water reports each regime cleanly."""
    mass_flow = np.array([0.2, 0.3, 0.0, 0.25, 0.25], dtype=float)
    supply = np.array([35.0, 40.0, 22.0, 18.0, 16.0], dtype=float)
    returned = np.array([30.0, 34.0, 22.0, 22.0, 21.0], dtype=float)

    heating_flow = LoopStatistics.heating_mass_flow(
        mass_flow_in_kg_per_second=mass_flow,
        supply_temperature_in_celsius=supply,
        return_temperature_in_celsius=returned,
    )
    assert heating_flow.tolist() == pytest.approx([0.2, 0.3, 0.0, 0.0, 0.0])
    assert LoopStatistics.steps_with_flow(heating_flow) == 2
    assert LoopStatistics.supply_mean_flow_weighted_in_celsius(
        supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=heating_flow
    ) == pytest.approx((0.2 * 35.0 + 0.3 * 40.0) / 0.5)
    assert LoopStatistics.return_mean_flow_weighted_in_celsius(
        return_temperature_in_celsius=returned, mass_flow_in_kg_per_second=heating_flow
    ) == pytest.approx((0.2 * 30.0 + 0.3 * 34.0) / 0.5)

    cooling = LoopStatistics.cooling_summary(
        mass_flow_in_kg_per_second=mass_flow,
        supply_temperature_in_celsius=supply,
        return_temperature_in_celsius=returned,
        seconds_per_timestep=900.0,
    )
    assert cooling is not None
    assert cooling["steps_with_flow"] == 2
    assert cooling["hours_with_flow"] == pytest.approx(0.5)
    assert cooling["supply_mean_flow_weighted_in_celsius"] == pytest.approx(17.0)
    assert cooling["return_mean_flow_weighted_in_celsius"] == pytest.approx(21.5)
    assert cooling["supply_p01_flow_weighted_in_celsius"] == pytest.approx(16.0)


def test_heating_only_loop_has_no_cooling_summary_even_with_tiny_noise() -> None:
    """A heating-only loop (including sub-microkelvin noise) returns cooling_summary=None."""
    mass_flow = np.array([0.2, 0.2, 0.0], dtype=float)
    supply = np.array([35.0, 20.0 - 1e-8, 15.0], dtype=float)
    returned = np.array([30.0, 20.0, 20.0], dtype=float)
    assert (
        LoopStatistics.cooling_summary(
            mass_flow_in_kg_per_second=mass_flow,
            supply_temperature_in_celsius=supply,
            return_temperature_in_celsius=returned,
            seconds_per_timestep=900.0,
        )
        is None
    )
    heating_flow = LoopStatistics.heating_mass_flow(
        mass_flow_in_kg_per_second=mass_flow,
        supply_temperature_in_celsius=supply,
        return_temperature_in_celsius=returned,
    )
    assert LoopStatistics.steps_with_flow(heating_flow) == 2


def test_cooling_only_loop_reports_empty_heating_and_populated_cooling() -> None:
    """A loop with only cooling steps reports 0 heating steps and full cooling statistics."""
    mass_flow = np.array([0.4, 0.4], dtype=float)
    supply = np.array([16.0, 18.0], dtype=float)
    returned = np.array([21.0, 23.0], dtype=float)
    heating_flow = LoopStatistics.heating_mass_flow(
        mass_flow_in_kg_per_second=mass_flow,
        supply_temperature_in_celsius=supply,
        return_temperature_in_celsius=returned,
    )
    assert LoopStatistics.steps_with_flow(heating_flow) == 0
    assert LoopStatistics.supply_mean_flow_weighted_in_celsius(
        supply_temperature_in_celsius=supply, mass_flow_in_kg_per_second=heating_flow
    ) is None
    cooling = LoopStatistics.cooling_summary(
        mass_flow_in_kg_per_second=mass_flow,
        supply_temperature_in_celsius=supply,
        return_temperature_in_celsius=returned,
        seconds_per_timestep=900.0,
    )
    assert cooling is not None
    assert cooling["steps_with_flow"] == 2
    assert cooling["supply_mean_flow_weighted_in_celsius"] == pytest.approx(17.0)
