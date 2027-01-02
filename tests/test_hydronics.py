"""Property tests of the hydronics library: circuit heat, supply limits and the mixed node.

``hypothesis`` is not a declared test dependency, so the properties are checked over seeded random sweeps: every
sweep draws from its own :class:`random.Random` with a fixed seed, so a failure reproduces exactly.

The checks are platform independent. A reference the tests compute in floats sums with :func:`math.fsum`, exactly
rounded on every Python, never with :func:`sum`, whose float rounding changed in Python 3.12. A property the
mathematics states exactly (a bound, a sign) is checked up to ``ULPS_OF_FLOAT_NOISE`` ulps of the temperatures'
scale, the rounding a handful of float operations can leave: a value that close to a bound counts as on it.
"""

import dataclasses
import math
import random
from decimal import Decimal, localcontext
from typing import ClassVar, Iterator, List, Tuple

import pytest

from hisim import hydronics, loadtypes as lt
from hisim.components import simple_water_storage
from hisim.config.context import SizingContext
from hisim.hydronics import Inflow, MixedNode, NodeStep, Water
from hisim.physics_constants import PhysicsConfig
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base


class Sweep:

    """The settings of the seeded random sweeps and of the float comparisons, a namespace."""

    #: The specific heat of water the library computes with, in J/(kg K).
    C_WATER = Water.SPECIFIC_HEAT_J_PER_KG_K
    #: The step lengths every sweep draws cases for, in s.
    STEP_LENGTHS_S = (60.0, 900.0, 3600.0)
    #: The cases drawn per step length.
    CASES_PER_STEP_LENGTH = 2000
    #: How many ulps of a temperature scale count as float noise: the closed form takes a few rounded operations
    #: from its arguments to ``T_mean`` and ``T_end``, each off by at most half an ulp of a value bounded by the scale.
    ULPS_OF_FLOAT_NOISE = 4


def float_noise(scale: float) -> float:
    """Return ``ULPS_OF_FLOAT_NOISE`` ulps of ``scale``: the distance below which two temperatures are one value."""
    return Sweep.ULPS_OF_FLOAT_NOISE * math.ulp(abs(scale))


class NodeCase:

    """One random node step: start temperature, inflows, loss, ambient, step length and heat capacity."""

    def __init__(self, rng: random.Random, dt_s: float) -> None:
        """Draw a case; about a fifth of the flows and losses are exactly zero."""
        self.t0_c = rng.uniform(5.0, 90.0)
        self.inflows = [
            Inflow(0.0 if rng.random() < 0.2 else rng.uniform(0.0, 0.5), rng.uniform(5.0, 90.0))
            for _ in range(rng.randint(0, 4))
        ]
        self.ua_w_per_k = 0.0 if rng.random() < 0.2 else rng.uniform(0.0, 10.0)
        self.t_amb_c = rng.uniform(-10.0, 30.0)
        self.dt_s = dt_s
        self.heat_capacity_j_per_k = rng.uniform(5.0, 2000.0) * Sweep.C_WATER

    def step(self) -> NodeStep:
        """The library's step of this case."""
        return MixedNode.step(
            t0_c=self.t0_c,
            inflows=self.inflows,
            ua_w_per_k=self.ua_w_per_k,
            t_amb_c=self.t_amb_c,
            dt_s=self.dt_s,
            heat_capacity_j_per_k=self.heat_capacity_j_per_k,
        )

    def temperatures(self) -> List[float]:
        """Every temperature the node can relax towards, and its start."""
        return [self.t0_c, self.t_amb_c] + [inflow.temperature_c for inflow in self.inflows]

    def scale(self) -> float:
        """The largest magnitude among the case's temperatures: every temperature of the step is bounded by it."""
        return max(abs(t) for t in self.temperatures())

    def equilibrium_c(self) -> float:
        """``T_inf``, or the start temperature for a node with neither flow nor loss.

        Evaluated as :meth:`MixedNode.step` evaluates it, each sum exactly rounded with :func:`math.fsum`, so the
        reference is the library's equilibrium to the bit on every Python version.
        """
        conductances = [inflow.mass_flow_kg_per_s * Sweep.C_WATER for inflow in self.inflows]
        conductance = math.fsum(conductances + [self.ua_w_per_k])
        if conductance == 0.0:
            return self.t0_c
        weighted = [g * inflow.temperature_c for g, inflow in zip(conductances, self.inflows, strict=True)]
        return math.fsum(weighted + [self.ua_w_per_k * self.t_amb_c]) / conductance


def node_cases(seed: int) -> List[NodeCase]:
    """``Sweep.CASES_PER_STEP_LENGTH`` cases at each of 60, 900 and 3600 s, drawn from ``seed``."""
    rng = random.Random(seed)
    return [NodeCase(rng, dt_s) for dt_s in Sweep.STEP_LENGTHS_S for _ in range(Sweep.CASES_PER_STEP_LENGTH)]


def phi_reference(a: float) -> Decimal:
    """``(1 - e^(-a)) / a`` to 50 significant digits for the float ``a`` (``a > 0``).

    The working precision grows with ``1/a`` so that ``1 - e^(-a)`` keeps 50 digits even for a subnormal ``a``.
    """
    exact = Decimal(a)
    with localcontext() as context:
        context.prec = 60 + max(0, -exact.adjusted())
        return (1 - (-exact).exp()) / exact


# --- constants -----------------------------------------------------------------------------------------------


def test_water_specific_heat_is_the_one_physics_config_states() -> None:
    """A ``PhysicsConfig`` water entry with its own specific heat would let two components heat water differently."""
    water = PhysicsConfig.get_properties_for_energy_carrier(lt.LoadTypes.WATER)
    assert water.specific_heat_capacity_in_joule_per_kg_per_kelvin == Water.SPECIFIC_HEAT_J_PER_KG_K


def test_a_standing_stream_has_the_idle_temperature() -> None:
    """A flowing stream keeps its own temperature, 0 °C included, and one without flow takes the temperature given."""
    assert Inflow(0.2, 30.0).temperature_or_idle_c(50.0) == 30.0
    assert Inflow(0.2, 0.0).temperature_or_idle_c(50.0) == 0.0
    assert Inflow(0.0, 30.0).temperature_or_idle_c(50.0) == 50.0


def test_water_density_is_the_storages_value_at_40_degrees() -> None:
    """A storage or ``PhysicsConfig`` with its own water density would give two masses for one volume.

    The library's density is 0.992 kg/l, water at 40 °C; the space-heating buffer, the hot-water tank and
    ``PhysicsConfig`` (which the heat distribution system turns its pipe volume into a mass with) read it.
    """
    assert Water.DENSITY_KG_PER_M3 == 992.0
    assert Water.DENSITY_KG_PER_LITER == 0.992
    buffer = simple_water_storage.SimpleHotWaterStorage(
        my_simulation_parameters=SimulationParameters.one_day_only(2021, 900),
        config=dataclasses.replace(
            simple_water_storage.SimpleHotWaterStorageConfig.preset_buffer("Buffer"),
            volume_heating_water_storage_in_liter=500.0,
            installation_location=lt.InstallationLocation.UNHEATED_SPACE,
        ).resolve(SizingContext()),
    )
    assert buffer.heat_capacity_in_joule_per_kelvin == pytest.approx(500.0 * 0.992 * Water.SPECIFIC_HEAT_J_PER_KG_K)
    water = PhysicsConfig.get_properties_for_energy_carrier(lt.LoadTypes.WATER)
    assert water.density_in_kg_per_m3 == Water.DENSITY_KG_PER_M3


# --- the small-a threshold -----------------------------------------------------------------------------------


def threshold_probe_points() -> List[float]:
    """Log-spaced ``a`` from 1e-15 to 100, and the floats around the threshold on both sides."""
    points = [10.0 ** (exponent / 4.0) for exponent in range(-60, 9)]
    below = above = MixedNode.SMALL_A_THRESHOLD
    for _ in range(4):
        below = math.nextafter(below, 0.0)
        above = math.nextafter(above, math.inf)
        points += [below, above]
    points += [MixedNode.SMALL_A_THRESHOLD, MixedNode.SMALL_A_THRESHOLD * 0.5, MixedNode.SMALL_A_THRESHOLD * 2.0, 5e-324, 1e-300]
    return sorted(points)


@pytest.mark.parametrize("a", threshold_probe_points())
def test_relaxation_factor_matches_a_fifty_digit_reference(a: float) -> None:
    """``phi(a)`` is within two ulps of ``(1 - e^(-a))/a`` evaluated in 50-digit decimal arithmetic.

    This is the proof of ``MixedNode.SMALL_A_THRESHOLD``: below it the Taylor polynomial (remainder ``a^4/120``), above it
    ``-expm1(-a)/a``; both sides of the switch and the switch itself are probed.
    """
    computed = MixedNode.relaxation_mean_factor(a)
    reference = phi_reference(a)
    error = abs(Decimal(computed) - reference) / reference
    assert error <= Decimal(2 * 2.0**-52), f"a={a!r}: relative error {error:.3e}"


def test_relaxation_factor_is_one_at_zero_without_division() -> None:
    """``a = 0`` (no flow, no loss) is the limit 1, not a ZeroDivisionError."""
    assert MixedNode.relaxation_mean_factor(0.0) == 1.0


def test_taylor_remainder_bound_at_the_threshold_is_below_an_ulp() -> None:
    """The documented bound: the first dropped term, ``a^4/120``, is under a fortieth of an ulp of 1."""
    assert MixedNode.SMALL_A_THRESHOLD**4 / 120.0 < 2.0**-52 / 40.0


# --- the mixed node: closed form -----------------------------------------------------------------------------


def reference_step(case: NodeCase) -> Tuple[Decimal, Decimal]:
    """Return ``(T_end, T_mean)`` of the node step in 50-digit decimal arithmetic, from the closed-form formulas."""
    with localcontext() as context:
        context.prec = 50
        c = Decimal(Sweep.C_WATER)
        conductance = sum((Decimal(i.mass_flow_kg_per_s) * c for i in case.inflows), Decimal(0)) + Decimal(
            case.ua_w_per_k
        )
        t0 = Decimal(case.t0_c)
        if conductance == 0:
            return t0, t0
        weighted = sum(
            (Decimal(i.mass_flow_kg_per_s) * c * Decimal(i.temperature_c) for i in case.inflows), Decimal(0)
        )
        t_inf = (weighted + Decimal(case.ua_w_per_k) * Decimal(case.t_amb_c)) / conductance
        a = conductance * Decimal(case.dt_s) / Decimal(case.heat_capacity_j_per_k)
        decay = (-a).exp()
        return t_inf + (t0 - t_inf) * decay, t_inf + (t0 - t_inf) * (1 - decay) / a


def test_step_matches_the_closed_form_in_fifty_digits() -> None:
    """A closed form evaluated with a cancellation or a wrong factor would miss the 50-digit reference by more than 1e-12 K."""
    for case in node_cases(seed=11)[::10]:
        result = case.step()
        t_end, t_mean = reference_step(case)
        assert abs(Decimal(result.t_end_c) - t_end) < Decimal("1e-12")
        assert abs(Decimal(result.t_mean_c) - t_mean) < Decimal("1e-12")


def rk4_reference(case: NodeCase, substeps: int) -> Tuple[float, float]:
    """``(T_end, T_mean)`` by integrating the node's ODE with classical Runge-Kutta, independent of the closed form."""
    conductances = [(i.mass_flow_kg_per_s * Sweep.C_WATER, i.temperature_c) for i in case.inflows]

    def derivative(temperature: float) -> float:
        gain = math.fsum(g * (t_in - temperature) for g, t_in in conductances)
        return (gain - case.ua_w_per_k * (temperature - case.t_amb_c)) / case.heat_capacity_j_per_k

    h = case.dt_s / substeps
    temperature = case.t0_c
    integral = 0.0
    for _ in range(substeps):
        # The state is (T, integral of T); RK4 on both, the integral's derivative being T itself.
        k1 = derivative(temperature)
        t2 = temperature + h / 2 * k1
        k2 = derivative(t2)
        t3 = temperature + h / 2 * k2
        k3 = derivative(t3)
        t4 = temperature + h * k3
        k4 = derivative(t4)
        integral += h / 6 * (temperature + 2 * t2 + 2 * t3 + t4)
        temperature += h / 6 * (k1 + 2 * k2 + 2 * k3 + k4)
    return temperature, integral / case.dt_s


def test_step_solves_the_node_equation() -> None:
    """An independent numerical integration of ``C dT/dt = sum m c (T_i - T) - UA (T - T_amb)`` agrees."""
    for case in node_cases(seed=12)[::200]:
        result = case.step()
        t_end, t_mean = rk4_reference(case, substeps=4000)
        assert result.t_end_c == pytest.approx(t_end, abs=1e-6)
        assert result.t_mean_c == pytest.approx(t_mean, abs=1e-6)


# --- the mixed node: properties -------------------------------------------------------------------------------


def test_exact_closure() -> None:
    """A node whose inflow heats and loss did not add up to ``C (T_end - T0)`` would create or lose energy."""
    worst = 0.0
    for case in node_cases(seed=1):
        result = case.step()
        stored = case.heat_capacity_j_per_k * (result.t_end_c - case.t0_c)
        recomputed_inflows = [
            i.mass_flow_kg_per_s * Sweep.C_WATER * (i.temperature_c - result.t_mean_c) * case.dt_s for i in case.inflows
        ]
        recomputed_loss = case.ua_w_per_k * (result.t_mean_c - case.t_amb_c) * case.dt_s
        assert result.heat_in_j_per_inflow == pytest.approx(recomputed_inflows, rel=1e-15, abs=0)
        assert result.loss_j == pytest.approx(recomputed_loss, rel=1e-15, abs=0)
        residual = math.fsum(result.heat_in_j_per_inflow) - result.loss_j - stored
        scale = math.fsum(abs(q) for q in result.heat_in_j_per_inflow) + abs(result.loss_j) + abs(stored)
        if scale == 0.0:
            assert residual == 0.0
            continue
        worst = max(worst, abs(residual) / scale)
    assert worst <= 1e-9, f"worst relative residual {worst:.3e}"


def test_no_overshoot() -> None:
    """``T_mean`` and ``T_end`` stay within ``[min, max]`` of ``T0``, the inflow temperatures and ``T_amb``.

    Exactly so in the mathematics; in floats ``T_inf`` is a rounded weighted mean, which can land an ulp outside
    the range when every temperature it weighs is the same, so the bound holds up to float noise.
    """
    for case in node_cases(seed=2):
        result = case.step()
        low, high = min(case.temperatures()), max(case.temperatures())
        noise = float_noise(case.scale())
        assert low - noise <= result.t_mean_c <= high + noise
        assert low - noise <= result.t_end_c <= high + noise


def test_monotone_relaxation_toward_equilibrium() -> None:
    """Over repeated steps with constant inflows ``T`` approaches ``T_inf`` monotonically and never passes it.

    Within each step the mean lies between the start and the end temperature. A temperature within float noise
    of ``T_inf`` is at the equilibrium: it has no side to stay on, so the sign check skips a step that starts or
    ends there. A step with ``a`` so large that ``1 - e^(-a)`` rounds to 1 lands on ``T_inf`` up to rounding.
    """
    for case in node_cases(seed=3)[::20]:
        t_inf = case.equilibrium_c()
        noise = float_noise(case.scale())
        temperature = case.t0_c
        distance = abs(temperature - t_inf)
        for _ in range(30):
            result = MixedNode.step(
                t0_c=temperature,
                inflows=case.inflows,
                ua_w_per_k=case.ua_w_per_k,
                t_amb_c=case.t_amb_c,
                dt_s=case.dt_s,
                heat_capacity_j_per_k=case.heat_capacity_j_per_k,
            )
            if abs(temperature - t_inf) > noise and abs(result.t_end_c - t_inf) > noise:
                assert (result.t_end_c - t_inf) * (temperature - t_inf) > 0.0, "passed the equilibrium"
            new_distance = abs(result.t_end_c - t_inf)
            assert new_distance <= distance + noise
            assert min(temperature, result.t_end_c) - noise <= result.t_mean_c
            assert result.t_mean_c <= max(temperature, result.t_end_c) + noise
            temperature, distance = result.t_end_c, new_distance


def test_zero_flow_and_zero_loss_leave_the_node_unchanged() -> None:
    """``m = 0`` and ``UA = 0``: the ``a -> 0`` limit gives ``T_mean = T_end = T0`` exactly."""
    rng = random.Random(4)
    for _ in range(500):
        t0 = rng.uniform(-20.0, 95.0)
        inflows = [Inflow(0.0, rng.uniform(5.0, 90.0)) for _ in range(rng.randint(0, 3))]
        result = MixedNode.step(
            t0_c=t0,
            inflows=inflows,
            ua_w_per_k=0.0,
            t_amb_c=rng.uniform(-10.0, 30.0),
            dt_s=rng.choice(Sweep.STEP_LENGTHS_S),
            heat_capacity_j_per_k=1e6,
        )
        assert result.t_end_c == t0
        assert result.t_mean_c == t0
        assert result.loss_j == 0.0
        assert all(q == 0.0 for q in result.heat_in_j_per_inflow)


def test_two_half_steps_equal_one_step() -> None:
    """One step of ``dt`` equals two steps of ``dt/2`` with the same inflows, to float precision.

    The end temperature agrees, the step mean is the mean of the two half-step means, and the inflow heats
    and the loss add up.
    """
    for case in node_cases(seed=5)[::4]:
        whole = case.step()
        half = case.dt_s / 2.0
        first = MixedNode.step(
            t0_c=case.t0_c,
            inflows=case.inflows,
            ua_w_per_k=case.ua_w_per_k,
            t_amb_c=case.t_amb_c,
            dt_s=half,
            heat_capacity_j_per_k=case.heat_capacity_j_per_k,
        )
        second = MixedNode.step(
            t0_c=first.t_end_c,
            inflows=case.inflows,
            ua_w_per_k=case.ua_w_per_k,
            t_amb_c=case.t_amb_c,
            dt_s=half,
            heat_capacity_j_per_k=case.heat_capacity_j_per_k,
        )
        scale = case.scale()
        assert whole.t_end_c == pytest.approx(second.t_end_c, rel=0, abs=8 * 2.0**-52 * scale)
        assert whole.t_mean_c == pytest.approx(
            (first.t_mean_c + second.t_mean_c) / 2.0, rel=0, abs=8 * 2.0**-52 * scale
        )
        joules = case.heat_capacity_j_per_k * scale + 1.0
        for q_whole, q_first, q_second in zip(
            whole.heat_in_j_per_inflow, first.heat_in_j_per_inflow, second.heat_in_j_per_inflow
        , strict=True):
            assert q_whole == pytest.approx(q_first + q_second, rel=1e-12, abs=1e-12 * joules)
        assert whole.loss_j == pytest.approx(first.loss_j + second.loss_j, rel=1e-12, abs=1e-12 * joules)


def test_cooling_inflow_brings_negative_heat() -> None:
    """A cooling inflow booked with a positive heat would make a cooling circuit heat its node."""
    result = MixedNode.step(
        t0_c=45.0,
        inflows=[Inflow(0.3, 7.0)],
        ua_w_per_k=0.0,
        t_amb_c=20.0,
        dt_s=900.0,
        heat_capacity_j_per_k=300.0 * Sweep.C_WATER,
    )
    assert result.t_end_c < result.t_mean_c < 45.0
    assert result.heat_in_j_per_inflow[0] < 0.0


# --- circuit heat ---------------------------------------------------------------------------------------------


class Circuit:

    """Keyword arguments of one valid circuit, the base the circuit tests vary, a namespace."""

    #: 0.1 kg/s from 50 to 60 °C.
    GOOD: ClassVar = {"mass_flow_kg_per_s": 0.1, "t_supply_c": 60.0, "t_return_c": 50.0}


def test_circuit_power_is_m_c_delta_t_and_refuses_a_negative_flow() -> None:
    """0.4 kg/s over 4.96 K carries 8293.12 W; a power that accepted a negative flow would book a finite wrong heat."""
    assert hydronics.circuit_power_w(mass_flow_kg_per_s=0.4, t_supply_c=35.0, t_return_c=30.04) == pytest.approx(
        8293.12, rel=1e-12
    )
    with pytest.raises(hydronics.NegativeMassFlowError):
        hydronics.circuit_power_w(mass_flow_kg_per_s=-0.1, t_supply_c=35.0, t_return_c=30.0)


def test_a_nan_passes_through_the_circuit_power_into_its_output() -> None:
    """The library does not check finiteness; a NaN reaches the output, where the check after the run names it."""
    assert math.isnan(hydronics.circuit_power_w(mass_flow_kg_per_s=0.1, t_supply_c=math.nan, t_return_c=30.0))
    assert math.isnan(
        hydronics.throttled_supply_temperature_c(unthrottled_supply_c=math.nan, return_c=60.0, supply_limit_c=80.0)
    )


def test_circuit_power_sign_rule() -> None:
    """Heating is positive, cooling negative, no flow or no lift zero; a mirrored or clipped heat would fail."""

    def power_w(**changes: float) -> float:
        """Return the circuit power in W of the good circuit with these changes."""
        return hydronics.circuit_power_w(**dict(Circuit.GOOD, **changes))

    assert power_w() > 0.0
    assert power_w(t_supply_c=7.0, t_return_c=12.0) < 0.0
    assert power_w(t_supply_c=7.0, t_return_c=12.0) == -power_w(t_supply_c=12.0, t_return_c=7.0)
    assert power_w(mass_flow_kg_per_s=0.0) == 0.0
    assert power_w(t_supply_c=50.0) == 0.0


def test_node_heat_equals_circuit_heat_with_the_step_mean_as_return() -> None:
    """A node that booked its inflow's heat against another temperature than its step mean would unbalance it."""
    result = MixedNode.step(
        t0_c=40.0,
        inflows=[Inflow(0.2, 60.0)],
        ua_w_per_k=2.0,
        t_amb_c=20.0,
        dt_s=900.0,
        heat_capacity_j_per_k=300.0 * Sweep.C_WATER,
    )
    circuit = hydronics.circuit_power_w(mass_flow_kg_per_s=0.2, t_supply_c=60.0, t_return_c=result.t_mean_c) * 900.0
    assert result.heat_in_j_per_inflow[0] == pytest.approx(circuit, rel=1e-15)


def test_an_idle_circuit_moves_no_water_and_supplies_its_return() -> None:
    """An idle circuit with a flow or a supply off its return would carry heat nobody booked."""
    idle = hydronics.FluidStream.idle(t_return_c=47.5)
    assert idle == hydronics.FluidStream(mass_flow_kg_per_s=0.0, t_supply_c=47.5, power_w=0.0)


def test_a_carrying_circuit_books_the_heat_its_flow_carries() -> None:
    """0.025 kg/s at 60 °C over a 40 °C return carry 2090 W; a stream booking another heat would unbalance the circuit.

    The power must be the bits :func:`hydronics.circuit_power_w` gives for the same three values, which the receiver
    derives; a negative flow must be refused rather than book a finite wrong heat.
    """
    stream = hydronics.FluidStream.carrying(mass_flow_kg_per_s=0.025, t_supply_c=60.0, t_return_c=40.0)
    assert stream.mass_flow_kg_per_s == 0.025
    assert stream.t_supply_c == 60.0
    assert stream.power_w == hydronics.circuit_power_w(mass_flow_kg_per_s=0.025, t_supply_c=60.0, t_return_c=40.0)
    assert stream.power_w == pytest.approx(2090.0, rel=1e-12)
    with pytest.raises(hydronics.NegativeMassFlowError):
        hydronics.FluidStream.carrying(mass_flow_kg_per_s=-0.01, t_supply_c=60.0, t_return_c=40.0)


def test_a_circuit_at_part_load_carries_the_averaged_flow_at_its_full_load_supply() -> None:
    """The documented example, and a ratio of 1, of 0 or outside [0, 1].

    A part-loaded stream that kept the full flow, or booked the full-load heat for the averaged flow, would book heat its
    water does not carry; a generator that does not run at all but published its full-load supply would show a hot
    outlet with no flow; a ratio outside [0, 1] is a controller error that must stop the step. The ratio 0.25 keeps
    the ratio and its complement apart, which 0.5 would not.
    """
    full_load = hydronics.FluidStream.carrying(mass_flow_kg_per_s=0.0144, t_supply_c=75.0, t_return_c=50.0)
    part = full_load.at_part_load(part_load_ratio=0.25, t_return_c=50.0)
    assert part.mass_flow_kg_per_s == pytest.approx(0.0036, rel=1e-12)
    assert part.t_supply_c == 75.0
    assert part.power_w == pytest.approx(376.2, rel=1e-12)
    assert full_load.at_part_load(part_load_ratio=1.0, t_return_c=50.0) is full_load
    assert full_load.at_part_load(part_load_ratio=0.0, t_return_c=50.0) == hydronics.FluidStream.idle(t_return_c=50.0)
    for ratio in (-0.1, 1.5):
        with pytest.raises(ValueError, match="part-load ratio"):
            full_load.at_part_load(part_load_ratio=ratio, t_return_c=50.0)


@pytest.mark.parametrize("part_load_ratio", [0.01, 0.3, 0.42, 0.6, 0.97])
def test_a_circuit_at_part_load_publishes_the_heat_of_the_flow_it_publishes(part_load_ratio: float) -> None:
    """The heat at part load is the heat of the averaged flow, bit for bit, not the ratio times the full-load heat.

    A receiver derives the heat from the flow, supply and return the owner publishes; a heat scaled from the full-load
    heat can differ from it in the last bit, and an energy balance that compares both would then see a residual. At
    each of these ratios the two differ for this circuit, so a return to the scaled heat fails here.
    """
    full_load = hydronics.FluidStream.carrying(mass_flow_kg_per_s=0.0731, t_supply_c=63.7, t_return_c=41.3)
    part = full_load.at_part_load(part_load_ratio=part_load_ratio, t_return_c=41.3)
    assert part.mass_flow_kg_per_s == part_load_ratio * 0.0731
    assert part.power_w == hydronics.circuit_power_w(mass_flow_kg_per_s=part.mass_flow_kg_per_s, t_supply_c=63.7, t_return_c=41.3)


# --- supply limits --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("unthrottled_supply_c", "return_c", "supply_limit_c", "expected_c"),
    [
        (70.0, 60.0, 80.0, 70.0),  # below the limit: the generator's own supply
        (80.0, 70.0, 80.0, 80.0),  # exactly at the limit: not throttled
        (82.0, 72.0, 80.0, 80.0),  # above it: the limit
        (95.0, 85.0, 80.0, 85.0),  # the return already above the limit: the return, never colder
    ],
)
def test_the_supply_is_throttled_at_its_limit_and_never_below_the_return(
    unthrottled_supply_c: float, return_c: float, supply_limit_c: float, expected_c: float
) -> None:
    """A throttle that passed the limit or cooled the circuit below its return would book wrong heat."""
    assert (
        hydronics.throttled_supply_temperature_c(
            unthrottled_supply_c=unthrottled_supply_c, return_c=return_c, supply_limit_c=supply_limit_c
        )
        == expected_c
    )


@pytest.mark.parametrize(
    ("unthrottled_supply_c", "return_c", "maximal_supply_c", "set_supply_c", "expected_c"),
    [
        (65.0, 55.0, 80.0, 70.0, 65.0),  # below both: the generator's own supply
        (75.0, 65.0, 80.0, 70.0, 70.0),  # the set temperature caps
        (85.0, 75.0, 80.0, 80.0, 80.0),  # the set temperature at the maximum: the maximum caps
        (78.0, 72.0, 80.0, 70.0, 72.0),  # the return above the set temperature: the return
        (70.0, 60.0, 80.0, 70.0, 70.0),  # exactly at the set temperature: not throttled
    ],
)
def test_the_hot_water_supply_is_capped_at_the_lower_of_maximum_and_set_temperature(
    unthrottled_supply_c: float, return_c: float, maximal_supply_c: float, set_supply_c: float, expected_c: float
) -> None:
    """A hot-water cap that ignored the set temperature would charge a whole step past the controller's target."""
    assert (
        hydronics.capped_hot_water_supply_temperature_c(
            unthrottled_supply_c=unthrottled_supply_c,
            return_c=return_c,
            maximal_supply_c=maximal_supply_c,
            set_supply_c=set_supply_c,
        )
        == expected_c
    )


def test_a_set_temperature_above_the_maximum_supply_is_refused() -> None:
    """A charge towards a set temperature the capped supply cannot reach would never end; the pair is refused."""
    with pytest.raises(hydronics.SetTemperatureAboveMaximumError, match="never ends"):
        hydronics.capped_hot_water_supply_temperature_c(
            unthrottled_supply_c=75.0, return_c=65.0, maximal_supply_c=75.0, set_supply_c=75.5
        )


# --- refusals ------------------------------------------------------------------------------------------------


class Refusals:

    """The arguments of one valid node step, the base the refusal tests vary, a namespace."""

    #: A 300 kg node at 40 °C charged at 0.2 kg/s and 60 °C for 900 s, losing 2 W/K to 20 °C.
    GOOD_STEP: ClassVar = {
        "t0_c": 40.0,
        "inflows": (Inflow(0.2, 60.0),),
        "ua_w_per_k": 2.0,
        "t_amb_c": 20.0,
        "dt_s": 900.0,
        "heat_capacity_j_per_k": 300.0 * Sweep.C_WATER,
    }


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("ua_w_per_k", -0.1, hydronics.NegativeHeatLossCoefficientError),
        ("heat_capacity_j_per_k", 0.0, hydronics.NonPositiveHeatCapacityError),
        ("dt_s", 0.0, hydronics.NonPositiveTimestepError),
        ("ua_w_per_k", math.nan, hydronics.NegativeHeatLossCoefficientError),
        ("heat_capacity_j_per_k", math.nan, hydronics.NonPositiveHeatCapacityError),
        ("dt_s", math.nan, hydronics.NonPositiveTimestepError),
        ("ua_w_per_k", math.inf, hydronics.NegativeHeatLossCoefficientError),
        ("heat_capacity_j_per_k", math.inf, hydronics.NonPositiveHeatCapacityError),
    ],
)
def test_node_constant_refusals(field: str, value: float, error: type) -> None:
    """A node built with a constant it cannot integrate with would compute nonsense on every step; it is refused."""
    constants = {
        "ua_w_per_k": Refusals.GOOD_STEP["ua_w_per_k"],
        "dt_s": Refusals.GOOD_STEP["dt_s"],
        "heat_capacity_j_per_k": Refusals.GOOD_STEP["heat_capacity_j_per_k"],
    }
    MixedNode.check_constants(**constants)  # type: ignore[arg-type]  # the good constants pass
    constants[field] = value
    with pytest.raises(error):
        MixedNode.check_constants(**constants)  # type: ignore[arg-type]  # the dict mixes the argument types


def test_loss_and_heat_capacity_are_checked_without_a_step_length() -> None:
    """A node without a loss passes; a loss below 0 and a heat capacity of 0 are refused, each with its own error."""
    MixedNode.check_loss_and_heat_capacity(ua_w_per_k=0.0, heat_capacity_j_per_k=8.9e5)
    with pytest.raises(hydronics.NegativeHeatLossCoefficientError, match="ua_w_per_k"):
        MixedNode.check_loss_and_heat_capacity(ua_w_per_k=-1.0, heat_capacity_j_per_k=8.9e5)
    with pytest.raises(hydronics.NonPositiveHeatCapacityError, match="heat_capacity_j_per_k"):
        MixedNode.check_loss_and_heat_capacity(ua_w_per_k=0.0, heat_capacity_j_per_k=0.0)


def test_node_step_refuses_a_negative_inflow() -> None:
    """A negative mass flow would turn an inflow into an outflow at the wrong temperature, a finite wrong heat."""
    with pytest.raises(hydronics.NegativeMassFlowError):
        step_with((Inflow(0.2, 60.0), Inflow(-1e-9, 50.0)))


def step_with(inflows: object) -> NodeStep:
    """Return the node step of ``Refusals.GOOD_STEP`` with these inflows."""
    return MixedNode.step(**{**Refusals.GOOD_STEP, "inflows": inflows})  # type: ignore[arg-type]  # mixed types


def test_a_node_step_reads_its_inflows_once() -> None:
    """A step that read a one-shot iterable twice would see no inflows the second time and book none."""
    inflows = (Inflow(0.2, 60.0), Inflow(0.05, 30.0))

    def one_shot() -> Iterator[Inflow]:
        """Yield the two inflows once."""
        yield from inflows

    by_generator = step_with(one_shot())
    assert by_generator == step_with(inflows)
    assert len(by_generator.heat_in_j_per_inflow) == 2


@pytest.mark.parametrize("a", [-1e-12, -1.0])
def test_relaxation_factor_refusals(a: float) -> None:
    """A negative exponent has no relaxation factor; returning one would hide a broken node."""
    with pytest.raises(hydronics.HydronicsError):
        MixedNode.relaxation_mean_factor(a)
