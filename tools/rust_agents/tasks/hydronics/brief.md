# Task: a Rust twin of `hisim/hydronics.py`, as a Python extension module

You are converting one Python module of HiSim, a household energy simulator, into Rust. The Python
module is the reference and must not change; your Rust version must give the same results for the
same inputs, and is checked by a differential test that calls both.

## What to read

- `/workspace/hisim/hydronics.py`: the module to convert (about 450 lines of code and docstrings,
  only `math` and `dataclasses`). Its docstrings state every rule.
- `/workspace/tests/test_hydronics.py`: its tests, for worked examples.
- `/task/check_twin.py`: the differential check you run (below).

`/workspace` is read-only except `/workspace/rust/`. Write nothing anywhere else. There is no git in
this container. The internet is reachable for crates.io.

## What to build

A Cargo crate in `/workspace/rust/hisim-hydronics/`, built with maturin into the Python extension
module **`hisim_rust_hydronics`** (PyO3, `crate-type = ["cdylib"]`, a `pyproject.toml` with
`build-backend = "maturin"`). Put the arithmetic in plain Rust functions and keep the PyO3 layer a
thin wrapper over them, so the Rust engine can later call the plain functions directly.

The module exposes exactly this. Every function takes its arguments **keyword-only**, with the
Python names (`#[pyo3(signature = (*, ...))]`):

| Python reference | `hisim_rust_hydronics` |
|---|---|
| `UnitConversion.JOULES_PER_WATT_HOUR`, `.JOULES_PER_KILOWATT_HOUR`, `.WATT_HOURS_PER_KILOWATT_HOUR`, `.LITERS_PER_CUBIC_METER` | module constants `JOULES_PER_WATT_HOUR`, `JOULES_PER_KILOWATT_HOUR`, `WATT_HOURS_PER_KILOWATT_HOUR`, `LITERS_PER_CUBIC_METER` |
| `Water.SPECIFIC_HEAT_J_PER_KG_K`, `.DENSITY_KG_PER_M3`, `.DENSITY_KG_PER_LITER` | `WATER_SPECIFIC_HEAT_J_PER_KG_K`, `WATER_DENSITY_KG_PER_M3`, `WATER_DENSITY_KG_PER_LITER` |
| `Brine.SPECIFIC_HEAT_J_PER_KG_K` | `BRINE_SPECIFIC_HEAT_J_PER_KG_K` |
| `MixedNode.SMALL_A_THRESHOLD` | `SMALL_A_THRESHOLD` |
| `circuit_power_w(*, mass_flow_kg_per_s, t_supply_c, t_return_c)` | `circuit_power_w(...)` → float |
| `FluidStream.idle(*, t_return_c)` | `fluid_stream_idle(...)` → `(mass_flow_kg_per_s, t_supply_c, power_w)` |
| `FluidStream.carrying(*, mass_flow_kg_per_s, t_supply_c, t_return_c)` | `fluid_stream_carrying(...)` → the same 3-tuple |
| `stream.at_part_load(*, part_load_ratio, t_return_c)` | `fluid_stream_at_part_load(*, stream, part_load_ratio, t_return_c)`, `stream` a 3-tuple → 3-tuple |
| `throttled_supply_temperature_c(*, unthrottled_supply_c, return_c, supply_limit_c)` | same name → float |
| `capped_hot_water_supply_temperature_c(*, unthrottled_supply_c, return_c, maximal_supply_c, set_supply_c)` | same name → float |
| `MixedNode.relaxation_mean_factor(a)` | `relaxation_mean_factor(*, a)` → float |
| `MixedNode.check_constants(*, ua_w_per_k, dt_s, heat_capacity_j_per_k)` | `check_constants(...)` → None |
| `MixedNode.step(*, t0_c, inflows, ua_w_per_k, t_amb_c, dt_s, heat_capacity_j_per_k)` | `mixed_node_step(...)`, `inflows` a list of `(mass_flow_kg_per_s, temperature_c)` tuples → `(t_end_c, t_mean_c, heat_in_j_per_inflow, loss_j)` with `heat_in_j_per_inflow` a tuple |

**Errors.** Wherever the Python code raises, raise a Python `ValueError` whose message starts with the
Python exception's class name and a colon, then the message: for example
`NegativeMassFlowError: mass_flow_kg_per_s must be >= 0 kg/s, got -1.0.` (`HydronicsError: ...` for
the base class, `ValueError: ...` where Python raises a plain `ValueError`). Raise in the same cases
and the same order of checks as Python.

## What "the same results" means

The check compares every float. **The goal is bit-identical results**; a result within relative
1e-9 or absolute 1e-12 still passes, and the check reports how many results were bit-identical.
To get there, reproduce the Python arithmetic operation by operation, in the same order:

- `math.fsum` is an **exactly rounded** sum (Shewchuk's algorithm, as in CPython's
  `Modules/mathmodule.c`), not a left-to-right sum. Implement it exactly; a naive `iter().sum()`
  differs in the last bits.
- `math.expm1` is the C library's `expm1`; Rust's `f64::exp_m1` calls the same function on Linux.
- NaN passes through where the docstrings say so; comparisons such as `not x >= 0.0` are written so
  that a NaN fails them: keep that logic exactly.
- `x == 1.0`, `a < threshold` and the like are exact comparisons: keep them.
- Python's `max`/`min` on floats return the first argument when the two compare equal and do not
  treat NaN specially; Rust's `f64::max`/`f64::min` ignore NaN. Write the comparison out as Python
  evaluates it.

Do not call into Python from Rust (no `PyModule::import`, no use of `hisim`): the twin must compute
everything itself. No `unsafe`.

## How to build and check

```bash
cd /workspace/rust/hisim-hydronics
export CARGO_TARGET_DIR=/tmp/target
maturin build --release --out /tmp/wheels
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_hydronics-*.whl
python /task/check_twin.py --cases 20000 --seed 1
cargo clippy --all-targets -- -D warnings
```

`check_twin.py` exits 0 when every case agrees, and lists the first disagreements with their inputs
otherwise. Iterate until it passes with several seeds and clippy is clean. Also write Rust unit
tests (`cargo test`) for the worked examples in the docstrings.

## When you are done

Finish with a short report: what you built, the last `check_twin.py` summary (including the count
of bit-identical results), anything you could not make identical and why, and the clippy result.
