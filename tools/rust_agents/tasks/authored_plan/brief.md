# Task: plan an authored energy-system file in Rust

A run without Python starts from the two files a user writes: the authored energy-system file
(`/workspace/energy_systems/household_heatpump_building_sizer.energy_system.yaml`) and the simulation parameters (bead
4fhq.38). Every step from the authored file to a running loop now exists in Rust, but each starts from a different
place:

- **configuring** (bead 4fhq.36.2): `rust/energy_system/src/configured_system.rs` and `configure.rs` turn the authored
  file's text into every entry's configuration before sizing, in the written form of a record's `config` block
  (`hisim_rust_wiring.configured_system`);
- **sizing** (4fhq.36.3, .36.4): `rust/config/` (`sizing_bridge.rs`, `resolve_sizing`) resolves every field left `AUTO`
  and gives every configuration after sizing in the written form, with its hand-over `Fields`
  (`hisim_rust_engine.sized_system`);
- **planning** (4fhq.73): `rust/executor/src/executor.rs`, `plan_of_record`, reads a *realized record* (the file Python
  writes after sizing, every component's complete `config` block and its input items) with
  `hisim_wiring::realized_record_json`, declares every component, plans the wiring and writes the loop plan with every
  component's hand-over.

Join them: the authored file configured, sized and planned, with no realized record in between. Python's path is
`hisim/energy_system/executor.py` (`build_energy_system`: read, expand, `configure_energy_system`, `resolve_sizing`, then
the wiring and the build) and `hisim/energy_system/record.py` (what a realized record holds: the sized configurations and
each entry's inputs). Read them, and the three Rust steps above, first.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else.

## What to produce

1. In `rust/executor/`, the plan of an authored file: configure the file's text, size the configurations, and give
   `plan_of_record`'s later steps (declarations, constructed system, wiring, loop plan, hand-overs) the components a
   realized record of the same system would give: each with its name, runtime name, class, configuration class, sized
   configuration in the hand-over form and its input items. Share those later steps with `plan_of_record` rather than
   copying them: `plan_of_record` and the new path differ only in where the components come from. Mirror Python's names
   (`build_energy_system`'s steps) where a Rust function does what a Python one does.

2. In `rust/simulator/python/src/lib.rs` (the engine module `hisim_rust_engine`), beside `plan_of_record`, one
   pyfunction `plan_of_authored(file_text: &str, parameters_text: &str, path_roots_json: &str, cache_directories:
   Vec<String>, inputs_directory: &str) -> String`: the loop plan as `plan_of_record` writes it. `parameters_text` is the
   run's simulation parameters as `plan_of_record` reads them; `path_roots_json` the `${var}` roots. Every component must
   declare in Rust: no declaration is handed in. A refusal is a `ValueError("<Python class>: <message>")`, as the
   module's other functions raise it.

Configuring, sizing and planning are reused, not rewritten. If a step lacks an entry point you need (for example a
configured entry's input items, or the sized hand-over `Fields` in the shape the planner reads), expose it from its crate
(`rust/energy_system/src/`, `rust/config/src/`) in its own clearly named function and say so in your report.

## Use the shared crates

Read `/workspace/system_docs/rust_coding_style.md` (§2 mirror the Python, §3 the shared crate, §4 the same bits). Do not
copy a helper a crate already has.

## Tests

Unit tests follow the style guide's §7: properties a reader can check (a field the file leaves `AUTO` reaches the plan
sized, an entry's inputs reach the plan's wires, the plan of an authored file and of its realized record are the same),
never a number pasted from Python. Agreement with Python is the oracle's:
`/workspace/tests/test_rust_pure_run.py::test_the_plan_of_an_authored_file_is_python_s` builds every setup the Rust
sizing covers in Python and compares your plan with Python's `plan_of`, hand-overs field by field, at 900 s and 60 s.
When a plan differs, compare your components with what `hisim_rust_wiring.realized_record` reads from the realized
record Python writes for the same setup (`tests/test_rust_executor.py`, `python_side`): the two must be the same.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd energy_system/python && maturin build --release --out /tmp/wheels)
(cd simulator/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/*.whl
# The tests build setups and need a writable cache: tests/conftest.py clears HISIM_CACHE_DIRECTORIES, so run them in
# a writable copy whose default cache is the warm cache volume.
rm -rf /tmp/ws && cp -a /workspace/. /tmp/ws/ && rm -rf /tmp/ws/hisim/inputs/cache && ln -sfn /home/agent/hisim-cache /tmp/ws/hisim/inputs/cache
cd /tmp/ws
HISIM_PURE_RUN_REQUIRED=1 HISIM_EXECUTOR_REQUIRED=1 python -m pytest -p no:cacheprovider -q -rfE \
    tests/test_rust_pure_run.py -k "plan_of_an_authored and household_heatpump_building_sizer and 900"
HISIM_PURE_RUN_REQUIRED=1 HISIM_EXECUTOR_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -rfE \
    tests/test_rust_pure_run.py -k plan_of_an_authored
HISIM_EXECUTOR_REQUIRED=1 HISIM_EXECUTOR_DECLARATIONS=rust python -m pytest -p no:cacheprovider -q -n 8 tests/test_rust_executor.py
```

Copy the checkout again after each Rust change you want the tests to see only if you changed something outside `rust/`
(you may not); the wheels are what the tests import. The gate also runs the configuring, sizing, record-reader and
wiring harnesses. **What passes:** every plan case passes, none skipped; the other harnesses still green; fmt and clippy
clean; the workspace's tests green; nothing changed outside `rust/executor/`, `rust/energy_system/src/`,
`rust/config/src/`, `rust/simulator/python/src/lib.rs`, `rust/simulator/python/Cargo.toml`, `rust/Cargo.toml` and
`rust/Cargo.lock`.

## When you are done

Report: how each of Python's steps maps to the Rust; what the authored path hands the planner and where each part comes
from; anything a crate lacked and what you exposed; the last check results.
