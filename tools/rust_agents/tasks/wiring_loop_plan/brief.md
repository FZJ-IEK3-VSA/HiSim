# Task: HiSim's loop plan in Rust, computed from a wired system: output slots, input sources, evaluation order, limits

You are writing a piece of HiSim, a household energy simulator, in Rust: the step that turns a wired system (the
components a run built, their ports and the wires between them) into the *loop plan* the Rust timestep loop runs
from. Python is the reference and must not change; your crate computes from the same input exactly the plan Python
computes, for every golden setup and every generated case.

`/workspace` is the repository, read-only except `/workspace/rust/`, and there you write only one crate,
`rust/energy_system/` (its `src/` and, if you need them, dependencies in its `Cargo.toml`, and `Cargo.lock`). Write
nothing anywhere else. The internet is reachable (crates.io, documentation, source code you want to read).

## What the loop plan is

A simulation is a list of components wired together through *step values*, one float per registered output (a
*slot*). Every time step the loop evaluates the components pass after pass, kind by kind, until no value moves by more
than 1e-4. The loop plan is what the loop needs for that: how many values a step holds, every component's output slots
and the slot each of its inputs reads, the order a pass evaluates the components in, and the loop's limits.

Today Python computes the plan from a built simulator (`hisim/rust_engine/rust_loop.py`, `plan_of`). A run without
Python has to compute it itself. Python writes down what that computation starts from as JSON, the *wired system*
(`tests/rust_references/wired_system.py`, `wired_system_of`): the step length and every component in the order added
with its name, class name, kind, outputs (field name, and the class name of the component a dynamic output stands
for, or null) and inputs (field name, and the component and output it reads, or null). Your crate reads that JSON and
returns the plan.

## What to read first

1. `/workspace/tests/rust_references/wired_system.py`, **the contract and the reference**: the module docstring states
   the wired system and every rule of the plan; `plan_from_wired_system` is the computation in about 70 lines of
   Python, from the JSON alone, and agrees with Python's plan on every golden setup. `loop_plan_of` is the plan your
   output is compared with.
2. `/workspace/hisim/evaluation_order.py`: `EvaluationOrder`, `ConstraintGraph` (`cycles`, `ordered`), `PhysicsOrder`
   and `L2Order`, the ordering rules within the physics and the L2 kind. Port them function by function.
3. `/workspace/hisim/simulator.py`: `EVALUATION_ORDER_OF_KINDS`, `evaluation_positions` (how the kind order and the
   two reordered kinds combine), `evaluation_order_of` (a component's sources), `maximum_passes_for_step_length`,
   `MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH` and `FORCED_CONVERGENCE_AFTER_PASSES`; and in `hisim/component.py`
   `SingleTimeStepValues.CONVERGENCE_THRESHOLD`.
4. `/workspace/hisim/component_wrapper.py`: `register_component_outputs` and `_register_output`, the rule that gives an
   output its slot or skips it (a dynamic output whose `source_component_class` names a class no component added
   before it has).
5. `/workspace/hisim/rust_engine/reference_loop.py`: `LoopPlan` and `ComponentPlan`, the plan's fields.
6. `/workspace/tests/test_rust_wiring.py`: the tests your crate must pass (below).
7. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here. It is written for component twins, but
   its rules hold for this crate too: one Rust module per Python module with the Python names, Python's operations and
   comparisons as written, `hisim_component::Refusal` for every error, no `unwrap`/`expect` outside tests, functions of at
   most 100 code lines and 6 arguments, doc comments on every item, the lints. `/workspace/rust/component/` holds
   `Refusal`; use it.

## What to build

`/workspace/rust/energy_system/` exists with a `Cargo.toml` and a placeholder `src/lib.rs` that refuses every call.
Replace it. Keep the two public functions the Python module calls, with their signatures:

```rust
pub fn loop_plan_json(wired_system_json: &str) -> Result<String, Refusal>;
pub fn evaluation_positions_of_kind_names(kinds: &[String], sources: &[Vec<usize>]) -> Result<EvaluationOrder, Refusal>;
```

and the public struct `EvaluationOrder { positions, physics_cycles, l2_cycles }` (all `Vec<usize>` or
`Vec<Vec<usize>>`, public fields). `/workspace/rust/energy_system/python/` (written, do not change it) wraps them
as the Python module `hisim_rust_wiring` with `loop_plan(json) -> json` and `evaluation_positions(kinds, sources)`.

Behind them, typed and usable from Rust, because the Rust executable will call this crate directly:

- a `WiredSystem` (serde) parsed from the JSON, refusing a missing or mistyped field;
- a `LoopPlan` with the fields of `loop_plan_of` (`number_of_values`, `components` with `name`, `kind`,
  `output_slots`, `input_sources`, then `evaluation_order`, `physics_cycles`, `l2_cycles`, `maximum_passes`,
  `convergence_threshold`, `forced_after_passes`), computed from a `WiredSystem` and serialized to the same JSON keys;
- the kinds as a Rust enum of the five kind names.

One module per Python module: `evaluation_order.rs` (`hisim/evaluation_order.py`), `simulator.rs` (the parts of
`Simulator` above), `component_wrapper.rs` (the output registration), `wired_system.rs`
(`tests/rust_references/wired_system.py`: the JSON and the plan computation), `reference_loop.rs` (`LoopPlan`), and unit
tests of what the harness does not show: a refusal's message, the docstring examples of `evaluation_order.py`.

## Getting the same plan

- **Slots**: component by component in the order added, each output in its order, the next slot unless its
  `source_component_class` is not null and names a class no *earlier* component has (a component's own class does not
  count); a skipped output's slot is -1 and takes no number. `number_of_values` counts the slots given.
- **Input sources**: the slot of the output an input reads (which can be -1, a skipped output), null for an
  unconnected input. A component's *sources* for the order are the positions of the components whose outputs its
  inputs read, skipped or not, itself included.
- **Evaluation order**: exactly `Simulator.evaluation_positions`: positions sorted stably by the rank of their kind,
  then the L2 positions replaced, in order, by `L2Order.ordered`'s and the physics positions by `PhysicsOrder.ordered`'s.
  `ConstraintGraph.ordered` takes the next block as the *minimum* of the ready blocks, blocks compared as tuples of
  positions; `cycles` returns the groups sorted the same way. Python's sets do not order anything here: every place
  that iterates one either sorts or takes a minimum, so a `BTreeSet` reproduces it.
- **Limits**: `maximum_passes` is `maximum_passes_for_step_length(seconds_per_timestep)`, an integer formula; read it
  and port its rounding exactly. `convergence_threshold` (1e-4) and `forced_after_passes` (10) are the Python constants.
- **Refusals**, as `Refusal::value_error` with a message naming what was wrong: a kind that is none of the five
  (quote it), an input reading an output no component of the system has (name both, `Component # Field`), a JSON field
  missing or of the wrong type. Never panic.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd energy_system/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_wiring-*.whl
cd /workspace

# the fast cases: hand-made and generated systems, 400 generated graphs, refusals (seconds)
HISIM_WIRING_IMPLEMENTATIONS=rust HISIM_WIRING_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -m base tests/test_rust_wiring.py

# every golden setup at 900 s and 60 s, built from its energy-system file (about a minute)
HISIM_WIRING_IMPLEMENTATIONS=rust HISIM_WIRING_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -m system_setups tests/test_rust_wiring.py
```

A failing golden case names the setup, the step length and the plan field that differs. To look at one setup's wired
system and plan, build it as `built_golden` in the test file does and print `wired_system_of` and `loop_plan_of`.

**What passes:** every case of `tests/test_rust_wiring.py` with `HISIM_WIRING_IMPLEMENTATIONS=rust`, none skipped,
and clippy clean. The plan is integers and two constants: it is equal or it is wrong.

## When you are done

Finish with a short report: the crate's modules and which Python each mirrors; the last results of the checks above;
anything you could not make equal and why; anything the guidelines or `hisim-component` made hard, missed or got wrong; and
the clippy result.
