"""Direct tests of the flow-weighted fluid-loop statistics, on arrays of a few steps.

A loop's result columns are its mass flow in kg/s and its supply and return temperatures in °C. The numbers below are
hand-computed: the weighted means are sums of mass flow times temperature over the flowing steps, the weighted 99th
percentile interpolates the sorted supply at a cumulative weight fraction of 0.99, and the plain time average keeps
the idle steps. Each test catches a statistic that would let idle water weight a temperature, count a stopped pump or
round its result before the report writes it.
"""

import numpy as np
import pytest

from hisim import hydronics, loadtypes as lt
from hisim.postprocessing.energy_balance.ports import DeclaredPorts
from hisim.postprocessing.energy_balance.statistics import LoopStatistics
from tests.test_energy_balance import loop_report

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


def test_the_cooling_steps_get_their_own_means_and_first_percentile() -> None:
    """The 1st percentile is weighted by the water: 0.1 kg/s at 10 °C beside 19.9 kg/s at 20 °C gives 10.05 °C, not the coldest step's 10 °C."""
    cooling = LoopStatistics.cooling_summary(
        cooling_mass_flow_in_kg_per_second=np.array([0.0, 0.1, 19.9]),
        supply_temperature_in_celsius=np.array([35.0, 10.0, 20.0]),
        return_temperature_in_celsius=np.array([30.0, 14.0, 24.0]),
        seconds_per_timestep=900.0,
    )
    assert cooling is not None
    assert cooling["steps_with_flow"] == 2 and cooling["hours_with_flow"] == pytest.approx(0.5)
    assert cooling["supply_mean_flow_weighted_in_celsius"] == pytest.approx(19.95)
    assert cooling["return_mean_flow_weighted_in_celsius"] == pytest.approx(23.95)
    assert cooling["supply_p01_flow_weighted_in_celsius"] == pytest.approx(10.0 + (0.01 - 0.005) / 0.995 * 10.0)


def test_a_loop_without_a_cooling_step_has_no_cooling_statistics() -> None:
    """No cooling flow gives None and not an entry of zeros."""
    temperatures = np.array([35.0, 30.0])
    assert LoopStatistics.cooling_summary(
        cooling_mass_flow_in_kg_per_second=np.zeros(2), supply_temperature_in_celsius=temperatures, return_temperature_in_celsius=temperatures, seconds_per_timestep=900.0
    ) is None


@pytest.mark.parametrize(("quantile", "supply_in_celsius"), [(0.1, 10.0), (0.4, 20.0), (0.5, 25.0), (0.99, 49.5)])
def test_a_supply_quantile_interpolates_between_the_sorted_steps(quantile: float, supply_in_celsius: float) -> None:
    """Five equal flows reach the fractions 0.2, 0.4, ... 1.0; a stopped loop has no quantile."""
    supplies = np.array([50.0, 10.0, 30.0, 20.0, 40.0])
    assert LoopStatistics.supply_quantile_flow_weighted_in_celsius(
        supply_temperature_in_celsius=supplies, mass_flow_in_kg_per_second=np.ones(5), quantile=quantile
    ) == pytest.approx(supply_in_celsius)
    assert LoopStatistics.supply_quantile_flow_weighted_in_celsius(
        supply_temperature_in_celsius=supplies, mass_flow_in_kg_per_second=np.zeros(5), quantile=quantile
    ) is None


def test_the_report_separates_the_heating_from_the_cooling_steps_of_one_loop() -> None:
    """Two heating steps, an idle one and two cooling ones: only the time average covers all five."""
    entry = loop_report([0.2, 0.3, 0.0, 0.1, 0.3], [35.0, 40.0, 22.0, 18.0, 16.0], [30.0, 34.0, 22.0, 22.0, 21.0]).loop_statistics()["loop Boiler.Flow"]
    assert entry["steps_with_flow"] == 2 and entry["hours_with_flow"] == pytest.approx(0.5)
    assert entry["supply_mean_flow_weighted_in_celsius"] == pytest.approx((0.2 * 35.0 + 0.3 * 40.0) / 0.5)
    assert entry["return_mean_flow_weighted_in_celsius"] == pytest.approx((0.2 * 30.0 + 0.3 * 34.0) / 0.5)
    assert entry["supply_p99_flow_weighted_in_celsius"] == pytest.approx(35.0 + (0.99 - 0.4) / 0.6 * 5.0)
    assert entry["supply_mean_time_average_in_celsius"] == pytest.approx((35.0 + 40.0 + 22.0 + 18.0 + 16.0) / 5.0)
    assert entry["cooling"] == {
        "steps_with_flow": 2,
        "hours_with_flow": pytest.approx(0.5),
        "supply_mean_flow_weighted_in_celsius": pytest.approx((0.1 * 18.0 + 0.3 * 16.0) / 0.4),
        "return_mean_flow_weighted_in_celsius": pytest.approx((0.1 * 22.0 + 0.3 * 21.0) / 0.4),
        "supply_p01_flow_weighted_in_celsius": pytest.approx(16.0),
    }


def test_a_loop_that_only_cools_reports_no_heating_step_and_its_time_average() -> None:
    """The heating fields are empty and the cooling entry holds both steps."""
    entry = loop_report([0.4, 0.4], [16.0, 18.0], [21.0, 23.0]).loop_statistics()["loop Boiler.Flow"]
    assert entry["steps_with_flow"] == 0 and entry["supply_mean_flow_weighted_in_celsius"] is None
    assert entry["supply_mean_time_average_in_celsius"] == pytest.approx(17.0)
    assert entry["cooling"]["steps_with_flow"] == 2


@pytest.mark.parametrize(("removed_in_watt", "cools"), [(0.99, False), (1.01, True)])
def test_the_statistics_call_the_same_steps_cooling_as_the_balance(removed_in_watt: float, cools: bool) -> None:
    """A supply colder than the return by less than 1 W of heat is noise in the ports, and so it is in the statistics."""
    excess_in_kelvin = removed_in_watt / (0.1 * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K)
    report = loop_report([0.1, 0.1], [40.0, 30.0], [35.0, 30.0 + excess_in_kelvin])
    entry = report.loop_statistics()["loop Boiler.Flow"]
    assert ("cooling" in entry) is cools
    assert entry["steps_with_flow"] == (1 if cools else 2)
    assert (lt.EnergyBalanceCarrier.COOLING in {series.port.carrier for series in report.declared.by_component["Boiler"]}) is cools


def test_hours_above_the_design_supply_count_a_step_of_either_direction() -> None:
    """Water of 38 °C reaches the 35 °C emitter also in a step in which it comes back warmer than it went."""
    entry = loop_report([0.1, 0.1, 0.1], [40.0, 38.0, 30.0], [35.0, 39.0, 28.0], design_supply_temperature_in_celsius=35.0).loop_statistics()["loop Boiler.Flow"]
    assert entry["cooling"]["steps_with_flow"] == 1
    assert entry["hours_above_design_supply"] == pytest.approx(0.5)


def test_only_heat_removed_beyond_the_noise_makes_a_cooling_step() -> None:
    """A negative heat at the noise is not cooling, one beyond it is."""
    assert DeclaredPorts.cooling_steps_of(np.array([1.0, -0.0001, -0.00025, -0.5]), 0.00025).tolist() == [False, False, False, True]
