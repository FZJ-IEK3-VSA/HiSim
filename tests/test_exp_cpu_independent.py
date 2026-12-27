"""The exponentials HiSim takes per time step come from math.exp, whose result does not depend on the CPU's vector unit.

``np.exp`` on a scalar runs numpy's vectorised loop. On a CPU with AVX512F (or wherever numpy's SIMD exponential is
compiled in) its last bit differs from the C library's ``exp`` on about 5 % of inputs, so a result computed with it
depends on the machine. ``math.exp`` calls the C library's ``exp``, the function Rust's ``f64::exp`` calls on Linux,
so the Rust twin of the simulation can match Python bit for bit. Bead hisim-component-physics-4g9.73.

Each test pins a function's result to the value ``math.exp`` gives, with exact equality, and makes ``np.exp`` raise
while the function runs. The second half is the guard that works on every machine: on a CPU without numpy's SIMD
exponential (the development machine of 2026-11-28 has no AVX, and there ``np.exp`` and ``math.exp`` agree on
200000 random inputs out of 200000), the values alone cannot tell the two apart.
"""

import math

import numpy as np
import pytest

from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.hydronics import Water
from hisim.subcomponents.pipe_water_node import PipeWaterNode
from hisim.subcomponents.pumps import ConstantFlowPump, PumpedWater


class ExpGuard:

    """Makes ``np.exp`` and ``np.expm1`` raise while a test runs."""

    @staticmethod
    def forbid_numpy_exp(monkeypatch: pytest.MonkeyPatch) -> None:
        """Replace ``np.exp`` and ``np.expm1`` with a function that raises, so a call to one fails the test on every CPU.

        Args:
            monkeypatch: The test's monkeypatch fixture; it restores both after the test.
        """

        def refuse(*args: object, **kwargs: object) -> None:
            raise AssertionError("np.exp or np.expm1 was called on the time-step path; use the math module, whose result does not depend on the CPU")

        monkeypatch.setattr(np, "exp", refuse)
        monkeypatch.setattr(np, "expm1", refuse)


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep", [60.0, 900.0])
@pytest.mark.parametrize("time_on_heating_in_seconds", [0.0, 600.0, 1234.5])
def test_the_heat_pump_start_up_ramp_is_math_exp(
    monkeypatch: pytest.MonkeyPatch, time_on_heating_in_seconds: float, seconds_per_timestep: float
) -> None:
    """The nominal-flow start-up ramp delivers the step mean ``1 - (tau / dt) e^(-t0 / tau) (1 - e^(-dt / tau))``, bit for bit.

    At 0.333 kg/s over 5 K the target is 6959.7 W, above the 1800 W minimum; the outlet is the return plus the
    ramped power over ``m c``. The expected value is computed with ``math.exp``.
    """
    ExpGuard.forbid_numpy_exp(monkeypatch)
    pump = ConstantFlowPump(design_mass_flow_in_kg_per_second=0.333)
    point = MoreAdvancedHeatPumpHPLib.nominal_flow_operating_point(
        pump=pump,
        return_temperature_in_celsius=40.0,
        lift_in_kelvin=5.0,
        minimal_thermal_power_in_watt=1800.0,
        time_on_heating_in_seconds=time_on_heating_in_seconds,
        seconds_per_timestep=seconds_per_timestep,
    )
    time_constant_in_seconds = MoreAdvancedHeatPumpHPLib.START_UP_TIME_CONSTANT_IN_SECONDS
    target_power_in_watt = 0.333 * PumpedWater.SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN * 5.0
    started_up_share = 1.0 - (time_constant_in_seconds / seconds_per_timestep) * math.exp(
        -time_on_heating_in_seconds / time_constant_in_seconds
    ) * (1.0 - math.exp(-seconds_per_timestep / time_constant_in_seconds))
    assert point.supply_temperature_in_celsius == PumpedWater.supply_temperature_in_celsius(
        heat_power_in_watt=target_power_in_watt * started_up_share, return_temperature_in_celsius=40.0, mass_flow_in_kg_per_second=0.333
    )


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep", [60.0, 900.0, 3600.0])
def test_the_pipe_water_closes_in_on_its_equilibrium_by_math_expm1(monkeypatch: pytest.MonkeyPatch, seconds_per_timestep: float) -> None:
    """The step mean of the water in the heating pipes is ``T_inf + (T_0 - T_inf) (1 - e^(-a)) / a``, bit for bit.

    0.27 kg/s at 35 °C enter water at 21 °C whose emitters give 7900 W; ``a = m c dt / C`` with 889,207 J/K.
    """
    ExpGuard.forbid_numpy_exp(monkeypatch)
    node = PipeWaterNode(heat_capacity_j_per_k=889_207.0, standing_conductance_w_per_k=0.0)
    step = node.step(t0_c=21.0, t_in_c=35.0, mass_flow_kg_per_s=0.27, heat_delivered_w=7900.0, dt_s=seconds_per_timestep)
    heat_capacity_flow_in_watt_per_kelvin = 0.27 * Water.SPECIFIC_HEAT_J_PER_KG_K
    exponent = heat_capacity_flow_in_watt_per_kelvin * seconds_per_timestep / 889_207.0
    equilibrium_in_celsius = 35.0 - 7900.0 / heat_capacity_flow_in_watt_per_kelvin
    assert step.t_mean_c == equilibrium_in_celsius + (21.0 - equilibrium_in_celsius) * (-math.expm1(-exponent) / exponent)
