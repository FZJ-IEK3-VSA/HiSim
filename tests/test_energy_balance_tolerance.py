"""How much energy may be missing before a balance fails the run: a fixed amount or a share of what flows, whichever is more."""

from __future__ import annotations

from typing import List

import numpy as np
import pytest

from hisim import loadtypes as lt
from hisim.contracts.energy_ports import EnergyPort
from hisim.postprocessing.energy_balance.check import Tolerance
from tests.test_energy_balance import CONSUMPTION, ELECTRICITY, PRODUCTION, SH, Column, Meter, report, wired_input


@pytest.mark.base
@pytest.mark.parametrize(
    ("residual", "throughput", "closes"),
    [(1e-6, 0.0, True), (-1.01e-6, 0.0, False), (0.99, 1000.0, True), (-1.01, 1000.0, False)],
    ids=["fixed_amount", "beyond_the_fixed_amount", "share", "beyond_the_share"],
)
def test_the_run_and_the_step_accept_the_larger_of_the_fixed_amount_and_the_share(residual: float, throughput: float, closes: bool) -> None:
    """With the shipped shares of 0.1 % the run and a step accept the same."""
    assert Tolerance().closes_over_the_run(residual, throughput) is closes
    assert Tolerance().steps_that_fail(np.array([residual]), np.array([throughput])).tolist() == [not closes]


@pytest.mark.base
@pytest.mark.parametrize(("residual", "closes"), [(0.9e-6, True), (1.1e-6, False)])
def test_a_step_with_nothing_passing_may_carry_a_microkilowatt_hour(residual: float, closes: bool) -> None:
    """A step whose only flow is a stray micro-kWh closes up to 1e-6 kWh of residual, not 0.1 % of it."""
    values = [0.0] * 1000
    values[3] = residual
    balance_report = report(
        [
            ("Pipe", "In", lt.Units.KWH, EnergyPort(CONSUMPTION, SH), values),
            ("Pipe", "Big", lt.Units.KWH, EnergyPort(CONSUMPTION, SH), [0.0, 1.0] + [0.0] * 998),
            ("Pipe", "Out", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [0.0, 1.0] + [0.0] * 998),
        ]
    )
    assert bool(balance_report.balances[0].step_failures.any()) is not closes
    assert balance_report.balances[0].closes is closes


@pytest.mark.base
@pytest.mark.parametrize(("missing", "closes"), [(0.9e-6, True), (1.1e-6, False), (-1.1e-6, False)])
def test_a_run_in_which_almost_nothing_flows_may_miss_a_microkilowatt_hour_in_all_three_checks(missing: float, closes: bool) -> None:
    """A component, the two ends of a link and a meter: what is missing over the run is judged by the fixed amount, not by its share.

    It is spread over ten steps, so that no step fails by itself.
    """
    taken, given = [2e-5 + missing / 10] * 10, [2e-5] * 10
    pipe = report([("Pipe", "In", lt.Units.KWH, EnergyPort(CONSUMPTION, SH), taken), ("Pipe", "Out", lt.Units.KWH, EnergyPort(PRODUCTION, SH), given)])
    assert not pipe.balances[0].step_failures.any()
    assert pipe.balances[0].closes is closes

    columns: List[Column] = [
        ("Tank", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), taken),
        ("Tank", "HeatOutForTheLoop", lt.Units.KWH, None, given),
        ("Loop", "Delivered", lt.Units.KWH, EnergyPort(PRODUCTION, SH), given),
    ]
    inputs = {"Loop": [wired_input("HeatFromTank", "Tank", "HeatOut"), wired_input("Received", "Tank", "HeatOutForTheLoop", EnergyPort(CONSUMPTION, SH))]}
    (link,) = report(columns, inputs=inputs).links
    assert link.closes is closes

    columns = [
        ("Heater", "ElectricityIn", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), given),
        ("Heater", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH, environment=lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS), given),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [4000.0 * value for value in taken]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0] * 10),
    ]
    inputs = {"Meter": [wired_input("Heater", "Heater", "ElectricityIn")]}
    (meter,) = report(columns, inputs=inputs, classes={"Meter": Meter}).meter_check.balances
    assert not meter.step_failures.any()
    assert meter.agrees is closes


@pytest.mark.base
@pytest.mark.parametrize("sign", [1, -1], ids=["missing", "surplus"])
def test_tiny_throughput_regime_closes_only_under_the_absolute_floor(sign: int) -> None:
    """3.4e-12 kWh total flow with 3.3e-12 kWh residual (~97 %) closes in both signs across component, link, and meter."""
    hi, lo = [3.4e-13] * 10, [1.0e-14] * 10
    taken, given = (hi, lo) if sign > 0 else (lo, hi)
    pipe = report([("Pipe", "In", lt.Units.KWH, EnergyPort(CONSUMPTION, SH), taken), ("Pipe", "Out", lt.Units.KWH, EnergyPort(PRODUCTION, SH), given)])
    assert not pipe.balances[0].step_failures.any()
    assert pipe.balances[0].closes is True
    assert abs(pipe.balances[0].residual_percent) > 90.0

    link_cols: List[Column] = [
        ("Tank", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), taken),
        ("Tank", "HeatOutForTheLoop", lt.Units.KWH, None, given),
        ("Loop", "Delivered", lt.Units.KWH, EnergyPort(PRODUCTION, SH), given),
    ]
    link_inputs = {"Loop": [wired_input("HeatFromTank", "Tank", "HeatOut"), wired_input("Received", "Tank", "HeatOutForTheLoop", EnergyPort(CONSUMPTION, SH))]}
    (link,) = report(link_cols, inputs=link_inputs).links
    assert link.closes is True

    meter_cols: List[Column] = [
        ("Heater", "ElectricityIn", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), given),
        ("Heater", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH, environment=lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS), given),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [4000.0 * value for value in taken]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0] * 10),
    ]
    (meter,) = report(meter_cols, inputs={"Meter": [wired_input("Heater", "Heater", "ElectricityIn")]}, classes={"Meter": Meter}).meter_check.balances
    assert not meter.step_failures.any()
    assert meter.agrees is True


@pytest.mark.base
@pytest.mark.parametrize("amount", [3.4e-12, 0.9e-6])
def test_one_sided_link_below_absolute_floor_still_fails(amount: float) -> None:
    """A transfer booked by only one side is refused even when smaller than 1e-6 kWh."""
    columns: List[Column] = [
        ("Tank", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [amount]),
        ("Loop", "Delivered", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [amount]),
    ]
    inputs = {"Loop": [wired_input("HeatFromTank", "Tank", "HeatOut")]}
    (link,) = report(columns, inputs=inputs).links
    assert link.received is None and link.one_sided is True
    assert link.closes is False


@pytest.mark.base
def test_tolerance_distinguishes_run_and_step_shares_and_validates_inputs() -> None:
    """Run and step shares stay independent, NaN/inf inputs never close, and invalid Tolerance fields are refused."""
    tol = Tolerance(annual_relative=0.01, step_relative=0.001, absolute_in_kilowatt_hour=1e-6)
    assert tol.closes_over_the_run(0.5, 100.0) is True
    assert tol.closes_over_the_run(1.5, 100.0) is False
    assert tol.steps_that_fail(np.array([0.05, 0.2]), np.array([100.0, 100.0])).tolist() == [False, True]
    assert tol.steps_that_fail(
        np.array([float("nan"), 0.0, 0.0, float("inf")]),
        np.array([100.0, float("nan"), float("inf"), float("inf")]),
    ).tolist() == [True, True, True, True]
    assert tol.closes_over_the_run(5e-7, float("nan")) is False
    assert tol.closes_over_the_run(float("nan"), 100.0) is False
    assert tol.closes_over_the_run(0.0, float("inf")) is False
    assert "max(1e-06 kWh, 1 % of throughput) over the run" in tol.describe()
    assert "max(1e-06 kWh, 0.1 % of step throughput) per step" in tol.describe()

    for bad_kwargs in (
        {"annual_relative": float("nan")},
        {"step_relative": float("inf")},
        {"absolute_in_kilowatt_hour": -1e-6},
        {"annual_relative": True},
    ):
        with pytest.raises(ValueError, match="finite non-negative"):
            Tolerance(**bad_kwargs)  # type: ignore[arg-type]  # intentional runtime validation check
    with pytest.raises(TypeError):
        Tolerance(1e-3, 1e-3, 1e-6)  # type: ignore[misc]  # pylint: disable=too-many-function-args  # intentional keyword-only check


@pytest.mark.base
def test_small_residuals_on_every_step_still_fail_the_annual_rule() -> None:
    """1000 steps of 0.1 Wh each, 0.9 mWh missing per step: each step is under 1e-6 kWh, the run is 0.9 % short."""
    balance_report = report(
        [
            ("Pipe", "In", lt.Units.WATT_HOUR, EnergyPort(CONSUMPTION, SH), [0.1] * 1000),
            ("Pipe", "Out", lt.Units.WATT_HOUR, EnergyPort(PRODUCTION, SH), [0.1 - 0.0009] * 1000),
        ]
    )
    (balance,) = balance_report.balances
    assert not balance.step_failures.any()
    assert not balance.closes
    assert balance.residual_percent == pytest.approx(0.9)
