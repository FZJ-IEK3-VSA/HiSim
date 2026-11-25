#!/usr/bin/env python3
"""Compare ``hisim.hydronics`` with its Rust twin ``hisim_rust_hydronics`` on the same inputs.

Every case calls the Python function and the Rust function with the same keyword arguments and compares
the outcome: the same exception class (the Rust message starts with the Python class name and a colon),
or floats that are bit-identical (``exact``), within relative 1e-9 or absolute 1e-12 (``close``, D7 of
``roadmap/rust_ideas/renovisor_rust_engine_spec.md``), or neither (``differ``). Both NaN counts as exact.

It exits 0 when no case differs, 1 otherwise, and prints a table per function and the first differing
cases. ``--json PATH`` also writes the counts, for the run's records.
"""

import argparse
import json
import math
import random
import struct
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Tuple

from hisim import hydronics as py

import hisim_rust_hydronics as rs  # pylint: disable=import-error

REL_TOL = 1e-9
ABS_TOL = 1e-12
Case = Tuple[str, Dict[str, Any]]


# ---------------------------------------------------------------- the Python side, as plain values


def py_stream(stream: "py.FluidStream") -> Tuple[float, float, float]:
    """A FluidStream as the twin's 3-tuple."""
    return (stream.mass_flow_kg_per_s, stream.t_supply_c, stream.power_w)


def py_call(function: str, kwargs: Dict[str, Any]) -> Any:
    """Call the Python reference for one of the twin's function names."""
    if function == "circuit_power_w":
        return py.circuit_power_w(**kwargs)
    if function == "fluid_stream_idle":
        return py_stream(py.FluidStream.idle(**kwargs))
    if function == "fluid_stream_carrying":
        return py_stream(py.FluidStream.carrying(**kwargs))
    if function == "fluid_stream_at_part_load":
        m, t, p = kwargs["stream"]
        stream = py.FluidStream(mass_flow_kg_per_s=m, t_supply_c=t, power_w=p)
        return py_stream(stream.at_part_load(part_load_ratio=kwargs["part_load_ratio"], t_return_c=kwargs["t_return_c"]))
    if function == "throttled_supply_temperature_c":
        return py.throttled_supply_temperature_c(**kwargs)
    if function == "capped_hot_water_supply_temperature_c":
        return py.capped_hot_water_supply_temperature_c(**kwargs)
    if function == "relaxation_mean_factor":
        return py.MixedNode.relaxation_mean_factor(kwargs["a"])
    if function == "check_constants":
        return py.MixedNode.check_constants(**kwargs)
    if function == "mixed_node_step":
        arguments = dict(kwargs)
        arguments["inflows"] = [py.Inflow(m, t) for m, t in kwargs["inflows"]]
        result = py.MixedNode.step(**arguments)
        return (result.t_end_c, result.t_mean_c, tuple(result.heat_in_j_per_inflow), result.loss_j)
    raise KeyError(function)


def outcome(call: Callable[[], Any], twin: bool) -> Tuple[str, Any]:
    """Run a call; return ('value', result) or ('error', the Python exception class name it stands for).

    On the Python side that is the exception's class name. On the twin's side it is the prefix of a
    ``ValueError``'s message before the first colon, the contract of the brief; any other exception, or a
    ``ValueError`` without that prefix, is named as it is and so never matches.
    """
    try:
        return "value", call()
    except Exception as error:  # pylint: disable=broad-except
        if not twin:
            return "error", type(error).__name__
        message = str(error)
        prefix = message.split(":", 1)[0]
        if type(error) is ValueError and ":" in message and prefix.isidentifier():
            return "error", prefix
        return "error", f"{type(error).__name__} without the contract's prefix: {message[:200]!r}"


# ---------------------------------------------------------------- comparison


def bits(x: float) -> int:
    """The IEEE-754 bit pattern of a float."""
    return struct.unpack("<q", struct.pack("<d", x))[0]


def compare_float(a: Any, b: Any) -> str:
    """'exact', 'close' or 'differ' for two values that should be floats."""
    if not isinstance(b, float) or not isinstance(a, float):
        return "exact" if a == b and type(a) is type(b) else "differ"
    if math.isnan(a) and math.isnan(b):
        return "exact"
    if bits(a) == bits(b) or (a == b == 0.0):
        return "exact" if bits(a) == bits(b) else "close"
    if math.isclose(a, b, rel_tol=REL_TOL, abs_tol=ABS_TOL):
        return "close"
    return "differ"


def compare(a: Any, b: Any) -> str:
    """Compare two results, nested tuples of floats or None, by their worst element."""
    if a is None or b is None:
        return "exact" if a is None and b is None else "differ"
    if isinstance(a, tuple) or isinstance(b, tuple):
        if not (isinstance(a, tuple) and isinstance(b, tuple)) or len(a) != len(b):
            return "differ"
        verdicts = [compare(x, y) for x, y in zip(a, b)]
        return "differ" if "differ" in verdicts else ("close" if "close" in verdicts else "exact")
    return compare_float(a, b)


# ---------------------------------------------------------------- cases


def temperature(rng: random.Random) -> float:
    """A temperature in °C, mostly physical, sometimes extreme."""
    pick = rng.random()
    if pick < 0.8:
        return rng.uniform(-20.0, 95.0)
    if pick < 0.95:
        return round(rng.uniform(0.0, 90.0), rng.choice([0, 1, 2]))
    return rng.choice([0.0, -0.0, 1e-300, -273.15, 1e6])


def mass_flow(rng: random.Random, allow_negative: bool = True) -> float:
    """A mass flow in kg/s, sometimes exactly zero, rarely negative."""
    pick = rng.random()
    if pick < 0.12:
        return 0.0
    if allow_negative and pick < 0.15:
        return -rng.uniform(1e-6, 1.0)
    return rng.choice([rng.uniform(0.0, 0.5), 10 ** rng.uniform(-8, 1)])


def generated_cases(rng: random.Random, count: int) -> Iterator[Case]:
    """Random cases over every function, mostly in physical ranges."""
    for _ in range(count):
        function = rng.choice([
            "circuit_power_w", "fluid_stream_idle", "fluid_stream_carrying", "fluid_stream_at_part_load",
            "throttled_supply_temperature_c", "capped_hot_water_supply_temperature_c", "relaxation_mean_factor",
            "check_constants", "mixed_node_step", "mixed_node_step", "mixed_node_step",
        ])
        if function == "circuit_power_w" or function == "fluid_stream_carrying":
            yield function, {"mass_flow_kg_per_s": mass_flow(rng), "t_supply_c": temperature(rng), "t_return_c": temperature(rng)}
        elif function == "fluid_stream_idle":
            yield function, {"t_return_c": temperature(rng)}
        elif function == "fluid_stream_at_part_load":
            m, t_sup, t_ret = mass_flow(rng, allow_negative=False), temperature(rng), temperature(rng)
            stream = py_stream(py.FluidStream.carrying(mass_flow_kg_per_s=m, t_supply_c=t_sup, t_return_c=t_ret))
            ratio = rng.choice([0.0, 1.0, rng.random(), rng.random(), -0.1, 1.1, math.nextafter(1.0, 0.0)])
            yield function, {"stream": stream, "part_load_ratio": ratio, "t_return_c": t_ret}
        elif function == "throttled_supply_temperature_c":
            yield function, {"unthrottled_supply_c": temperature(rng), "return_c": temperature(rng), "supply_limit_c": temperature(rng)}
        elif function == "capped_hot_water_supply_temperature_c":
            maximal = temperature(rng)
            set_supply = rng.choice([maximal, maximal - rng.uniform(0, 20), temperature(rng)])
            yield function, {"unthrottled_supply_c": temperature(rng), "return_c": temperature(rng),
                             "maximal_supply_c": maximal, "set_supply_c": set_supply}
        elif function == "relaxation_mean_factor":
            yield function, {"a": rng.choice([10 ** rng.uniform(-12, 3), 10 ** rng.uniform(-6, -3), rng.uniform(0, 5), 0.0])}
        elif function == "check_constants":
            yield function, {"ua_w_per_k": rng.choice([rng.uniform(0, 5), 0.0, -0.5]),
                             "dt_s": rng.choice([60.0, 900.0, 3600.0, 0.0, -1.0, rng.uniform(1, 7200)]),
                             "heat_capacity_j_per_k": rng.choice([rng.uniform(1e3, 1e8), 0.0, -1.0])}
        else:
            inflows = [(mass_flow(rng), temperature(rng)) for _ in range(rng.choice([0, 1, 1, 2, 2, 3, 4, 6]))]
            yield function, {"t0_c": temperature(rng), "inflows": inflows,
                             "ua_w_per_k": rng.choice([rng.uniform(0, 5), 0.0]), "t_amb_c": temperature(rng),
                             "dt_s": rng.choice([60.0, 900.0, 3600.0, rng.uniform(1, 7200)]),
                             "heat_capacity_j_per_k": rng.choice([rng.uniform(1e5, 2e6), 10 ** rng.uniform(3, 9)])}


def fixed_cases() -> Iterator[Case]:
    """The edges every twin must get right, from the docstrings and the branches."""
    threshold = py.MixedNode.SMALL_A_THRESHOLD
    for a in [0.0, threshold, math.nextafter(threshold, 0.0), math.nextafter(threshold, 1.0), 1.0, 1e-300, 700.0, 1e6,
              -0.0, -1e-300, float("nan"), float("inf")]:
        yield "relaxation_mean_factor", {"a": a}
    yield "circuit_power_w", {"mass_flow_kg_per_s": 0.4, "t_supply_c": 35.0, "t_return_c": 30.04}
    yield "circuit_power_w", {"mass_flow_kg_per_s": float("nan"), "t_supply_c": 35.0, "t_return_c": 30.0}
    yield "throttled_supply_temperature_c", {"unthrottled_supply_c": float("nan"), "return_c": 50.0, "supply_limit_c": 80.0}
    for ret in [72.0, 85.0, 60.0, 80.0]:
        yield "throttled_supply_temperature_c", {"unthrottled_supply_c": ret + 10.0, "return_c": ret, "supply_limit_c": 80.0}
    yield "throttled_supply_temperature_c", {"unthrottled_supply_c": 90.0, "return_c": 0.0, "supply_limit_c": -0.0}
    yield "throttled_supply_temperature_c", {"unthrottled_supply_c": 90.0, "return_c": -0.0, "supply_limit_c": 0.0}
    yield "throttled_supply_temperature_c", {"unthrottled_supply_c": 90.0, "return_c": float("nan"), "supply_limit_c": 80.0}
    yield "capped_hot_water_supply_temperature_c", {"unthrottled_supply_c": 75.0, "return_c": 65.0, "maximal_supply_c": 80.0, "set_supply_c": 70.0}
    yield "capped_hot_water_supply_temperature_c", {"unthrottled_supply_c": 75.0, "return_c": 65.0, "maximal_supply_c": 70.0, "set_supply_c": 80.0}
    yield "capped_hot_water_supply_temperature_c", {"unthrottled_supply_c": 75.0, "return_c": 65.0, "maximal_supply_c": 0.0, "set_supply_c": -0.0}
    yield "mixed_node_step", {"t0_c": 50.0, "inflows": [(0.2, 70.0)], "ua_w_per_k": 0.0, "t_amb_c": 20.0, "dt_s": 900.0,
                              "heat_capacity_j_per_k": 248 * 4180.0}
    yield "mixed_node_step", {"t0_c": 50.0, "inflows": [], "ua_w_per_k": 0.0, "t_amb_c": 20.0, "dt_s": 900.0, "heat_capacity_j_per_k": 1e6}
    yield "mixed_node_step", {"t0_c": 50.0, "inflows": [(0.0, 70.0), (0.0, 10.0)], "ua_w_per_k": 0.0, "t_amb_c": 20.0,
                              "dt_s": 900.0, "heat_capacity_j_per_k": 1e6}
    yield "mixed_node_step", {"t0_c": 50.0, "inflows": [(0.1, 70.0), (-0.1, 10.0)], "ua_w_per_k": 0.5, "t_amb_c": 20.0,
                              "dt_s": 900.0, "heat_capacity_j_per_k": 1e6}
    # Sums where a left-to-right sum and an exactly rounded one differ in the last bits.
    yield "mixed_node_step", {"t0_c": 40.0, "inflows": [(1e3, 1e16), (1.0, 1.0), (1e3, -1e16)], "ua_w_per_k": 1.0,
                              "t_amb_c": 3.0, "dt_s": 60.0, "heat_capacity_j_per_k": 1e9}
    yield "mixed_node_step", {"t0_c": 45.0, "inflows": [(0.1, 55.1), (0.2, 35.3), (0.3, 65.7), (0.7, 12.9)], "ua_w_per_k": 0.83,
                              "t_amb_c": 18.4, "dt_s": 900.0, "heat_capacity_j_per_k": 1.04e6}
    yield "fluid_stream_at_part_load", {"stream": (0.0144, 75.0, 0.0144 * 4180.0 * 25.0), "part_load_ratio": 0.25, "t_return_c": 50.0}
    yield "fluid_stream_at_part_load", {"stream": (0.0144, 75.0, 1504.8), "part_load_ratio": float("nan"), "t_return_c": 50.0}
    for constants in [(float("nan"), 900.0, 1e6), (0.5, float("nan"), 1e6), (0.5, 900.0, float("nan")), (-1.0, 0.0, 0.0)]:
        yield "check_constants", dict(zip(["ua_w_per_k", "dt_s", "heat_capacity_j_per_k"], constants))


def holdout_cases(seed: int) -> Iterator[Case]:
    """The gate's held-out cases, from /task/holdout when it is visible."""
    holdout = Path(__file__).resolve().parent / "holdout" / "cases.py"
    if not holdout.is_file():
        return iter(())
    namespace: Dict[str, Any] = {}
    exec(compile(holdout.read_text(encoding="utf-8"), str(holdout), "exec"), namespace)  # pylint: disable=exec-used
    return namespace["cases"](random.Random(seed))


# ---------------------------------------------------------------- main


def check_constants_module() -> List[str]:
    """Compare the module constants; return the names that differ or are missing."""
    expected = {
        "JOULES_PER_WATT_HOUR": py.UnitConversion.JOULES_PER_WATT_HOUR,
        "JOULES_PER_KILOWATT_HOUR": py.UnitConversion.JOULES_PER_KILOWATT_HOUR,
        "WATT_HOURS_PER_KILOWATT_HOUR": py.UnitConversion.WATT_HOURS_PER_KILOWATT_HOUR,
        "LITERS_PER_CUBIC_METER": py.UnitConversion.LITERS_PER_CUBIC_METER,
        "WATER_SPECIFIC_HEAT_J_PER_KG_K": py.Water.SPECIFIC_HEAT_J_PER_KG_K,
        "WATER_DENSITY_KG_PER_M3": py.Water.DENSITY_KG_PER_M3,
        "WATER_DENSITY_KG_PER_LITER": py.Water.DENSITY_KG_PER_LITER,
        "BRINE_SPECIFIC_HEAT_J_PER_KG_K": py.Brine.SPECIFIC_HEAT_J_PER_KG_K,
        "SMALL_A_THRESHOLD": py.MixedNode.SMALL_A_THRESHOLD,
    }
    return [name for name, value in expected.items() if compare_float(value, getattr(rs, name, None)) != "exact"]


def main() -> int:
    """Run every case and report."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", type=int, default=20000, help="random cases (default: %(default)s)")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--show", type=int, default=10, help="differing cases to print (default: %(default)s)")
    parser.add_argument("--json", help="write the counts to this file")
    arguments = parser.parse_args()

    rng = random.Random(arguments.seed)
    cases = list(fixed_cases()) + list(generated_cases(rng, arguments.cases)) + list(holdout_cases(arguments.seed + 7919))
    counts: Dict[str, Dict[str, int]] = {}
    differing: List[str] = []
    for function, kwargs in cases:
        expected = outcome(lambda: py_call(function, kwargs), twin=False)
        twin = getattr(rs, function, None)
        got = outcome(lambda: twin(**kwargs), twin=True) if twin is not None else ("error", "missing in hisim_rust_hydronics")
        if expected[0] != got[0]:
            verdict = "differ"
        elif expected[0] == "error":
            verdict = "exact" if expected[1] == got[1] else "differ"
        else:
            verdict = compare(expected[1], got[1])
        counts.setdefault(function, {"exact": 0, "close": 0, "differ": 0})[verdict] += 1
        if verdict == "differ" and len(differing) < arguments.show:
            differing.append(f"{function}({kwargs!r})\n    python: {expected!r}\n    rust:   {got!r}")

    bad_constants = check_constants_module()
    total = {key: sum(c[key] for c in counts.values()) for key in ("exact", "close", "differ")}
    print(f"{'function':<40} {'exact':>8} {'close':>8} {'differ':>8}")
    for function, c in sorted(counts.items()):
        print(f"{function:<40} {c['exact']:>8} {c['close']:>8} {c['differ']:>8}")
    print(f"{'total':<40} {total['exact']:>8} {total['close']:>8} {total['differ']:>8}")
    print(f"constants differing or missing: {bad_constants or 'none'}")
    for text in differing:
        print("\n" + text)
    passed = total["differ"] == 0 and not bad_constants
    print(f"\n{'PASS' if passed else 'FAIL'}: {len(cases)} cases, {total['exact']} bit-identical, {total['close']} within "
          f"rel {REL_TOL:g} / abs {ABS_TOL:g}, {total['differ']} differing")
    if arguments.json:
        Path(arguments.json).write_text(json.dumps({"passed": passed, "total": total, "per_function": counts,
                                                    "constants": bad_constants}, indent=2) + "\n", encoding="utf-8")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
