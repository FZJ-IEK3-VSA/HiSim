"""Held-out cases of the hydronics task: run by the gate, hidden from the agent during its session.

``check_twin.py`` executes this file and calls ``cases(rng)``, which yields ``(function, kwargs)``
pairs like its own generator. These families stress what a twin fitted to the visible cases might
get wrong: many inflows of mixed magnitude (the exactly rounded sum), the Taylor/expm1 threshold
from both sides, large relaxation exponents, subnormal and signed-zero values, and ties.
"""

import math


def cases(rng):
    """Yield the held-out cases."""
    threshold = 1e-4
    for _ in range(3000):
        inflows = [(10 ** rng.uniform(-9, 2), rng.choice([rng.uniform(-30, 100), 10 ** rng.uniform(-3, 12), -(10 ** rng.uniform(-3, 12))]))
                   for _ in range(rng.randint(5, 40))]
        yield "mixed_node_step", {"t0_c": rng.uniform(-10, 90), "inflows": inflows, "ua_w_per_k": 10 ** rng.uniform(-6, 3),
                                  "t_amb_c": rng.uniform(-20, 30), "dt_s": rng.choice([1.0, 60.0, 900.0, 3600.0, 86400.0]),
                                  "heat_capacity_j_per_k": 10 ** rng.uniform(2, 10)}
    for _ in range(1000):
        # Large terms that cancel around small ones: a sum that is not exactly rounded is off by far more than 1e-9.
        big = 10 ** rng.uniform(10, 16)
        flow = 10 ** rng.uniform(0, 3)
        middle = [(rng.uniform(0.01, 2.0), rng.uniform(-10, 90)) for _ in range(rng.randint(1, 4))]
        inflows = [(flow, big)] + middle + [(flow, -big)]
        rng.shuffle(inflows)
        yield "mixed_node_step", {"t0_c": rng.uniform(10, 60), "inflows": inflows, "ua_w_per_k": rng.uniform(0, 2),
                                  "t_amb_c": rng.uniform(0, 25), "dt_s": rng.choice([60.0, 900.0]),
                                  "heat_capacity_j_per_k": 10 ** rng.uniform(8, 11)}
    for _ in range(2000):
        a = threshold * (1 + rng.uniform(-1e-6, 1e-6))
        yield "relaxation_mean_factor", {"a": a}
        yield "relaxation_mean_factor", {"a": 10 ** rng.uniform(1, 2.9)}
    for k in range(-40, 41):
        yield "relaxation_mean_factor", {"a": threshold + k * math.ulp(threshold)}
    for _ in range(1000):
        # A node with a tiny flow into a huge heat capacity: the Taylor branch inside the step.
        yield "mixed_node_step", {"t0_c": rng.uniform(10, 60), "inflows": [(10 ** rng.uniform(-9, -6), rng.uniform(10, 80))],
                                  "ua_w_per_k": 10 ** rng.uniform(-9, -5), "t_amb_c": rng.uniform(0, 25), "dt_s": 60.0,
                                  "heat_capacity_j_per_k": 10 ** rng.uniform(7, 10)}
    for value in [5e-324, -5e-324, 2.2250738585072014e-308, 0.0, -0.0]:
        yield "circuit_power_w", {"mass_flow_kg_per_s": abs(value), "t_supply_c": value, "t_return_c": -value}
        yield "throttled_supply_temperature_c", {"unthrottled_supply_c": 1.0, "return_c": value, "supply_limit_c": -value}
        yield "relaxation_mean_factor", {"a": abs(value)}
    for _ in range(500):
        limit = rng.uniform(40, 90)
        yield "throttled_supply_temperature_c", {"unthrottled_supply_c": math.nextafter(limit, 200.0), "return_c": limit, "supply_limit_c": limit}
        yield "capped_hot_water_supply_temperature_c", {"unthrottled_supply_c": limit + 5, "return_c": limit - 5,
                                                        "maximal_supply_c": limit, "set_supply_c": limit}
        yield "capped_hot_water_supply_temperature_c", {"unthrottled_supply_c": limit + 5, "return_c": limit - 5,
                                                        "maximal_supply_c": limit, "set_supply_c": math.nextafter(limit, 200.0)}
        m, t_sup, t_ret = rng.uniform(0, 0.3), rng.uniform(30, 80), rng.uniform(20, 60)
        stream = (m, t_sup, m * 4180.0 * (t_sup - t_ret))
        for ratio in [math.nextafter(0.0, 1.0), 5e-324, math.nextafter(1.0, 0.0), math.nextafter(1.0, 2.0), -0.0]:
            yield "fluid_stream_at_part_load", {"stream": stream, "part_load_ratio": ratio, "t_return_c": t_ret}
