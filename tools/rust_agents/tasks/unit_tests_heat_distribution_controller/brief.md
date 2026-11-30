# Task: the unit tests of `components/heat_distribution_system/heat_distribution_controller` state properties a reader can check, not numbers copied from Python

You are improving the tests of one Rust crate of HiSim, a household energy simulator: `/workspace/rust/components/heat_distribution_system/heat_distribution_controller/`
(package `hisim-heat-distribution-controller`), the Rust port of a Python component. The crate's code is accepted and stays exactly as it is.
Its unit tests were written to an old rule, now withdrawn: they hold values computed with Python and pasted in, such
as `(3000.0, 40.0, 20.0, 0.35, 37.94941900205058, 2999.9999999999977)`. Rewrite them to the current rule.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else.

## The rule (`/workspace/system_docs/rust_coding_style.md` §7, read it first)

- **A unit test states a property a reader can check.** Round inputs, and expected values that follow from the law the
  function implements, worked out in the test or its comment. For example, 0.5 kg/s of water (c_p 4180 J/(kg K))
  cooled from 40 °C to 30 °C delivers 0.5 × 4180 × 10 = 20 900 W; the return temperature never crosses the room's; a
  demand above what the flow carries is clamped to it; zero demand gives zero power; a cumulative total is the sum of
  its steps; a value at full load equals the stated full-load value.
- **Edges are tested by the branch they take**: an infinity, a NaN, `-0.0` or a subnormal input takes the branch
  Python's code takes, and the test checks what that branch's law gives (an infinite demand is clamped to what the flow
  carries; a NaN demand is refused with Python's class), not a recorded number.
- **Agreement with Python is not the unit tests' job.** The harness (`/workspace/tests/rust_twins/test_heat_distribution_controller.py`)
  compares the crate with Python on every case, live; a test that only repeats a number Python printed is deleted, not
  rewritten, when the harness already covers that case.
- **A fixed external value stays, with its source on the same line** (`// source: ...`): a constant Python's code states
  (`3.6e6` J per kWh), a standard's table, a sha256 of a known text.
- Every refusal test stays: Python's class and the part of the message a caller reads.
- Each test's doc comment names the failure it catches.

Keep or strengthen what each old test checked; never weaken a check into nothing. Where a pasted value checked an
exact bit pattern that matters (Python's operation order), express it as a property of the operation order instead
(for example, that `a + b + c` is summed left to right: a case where the two orders give different bits, built from
round numbers in the test), or leave it to the harness and say so in your report.

## What may change

Only the tests of `/workspace/rust/components/heat_distribution_system/heat_distribution_controller/`: `src/tests.rs`, files under `tests/`, and the `#[cfg(test)] mod tests`
at the end of a source file. Every source file must stay byte-identical up to its `#[cfg(test)]` line; the gate
compares them. Nothing else in the repository, no other crate, no `Cargo.toml` change.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test -p hisim-heat-distribution-controller
# the long literals left in the crate's test code (each must carry `// source:` on its line):
bash /task/literals.sh /workspace/rust/components/heat_distribution_system/heat_distribution_controller
(cd components/heat_distribution_system/heat_distribution_controller/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_heat_distribution_controller-*.whl
cd /workspace
HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 \
    HISIM_TWIN_TRACES=/task/traces python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_heat_distribution_controller.py
```

**What passes:** the crate's code unchanged up to each `#[cfg(test)]`, `literals.sh` reporting nothing, fmt and clippy
clean, `cargo test -p hisim-heat-distribution-controller` green with at least as many tests as before minus those you deleted as harness
duplicates, and the harness with its traces on the Rust module.

## When you are done

Report: per test you changed, what it checked before and the property it checks now; the tests you deleted as harness
duplicates and which harness case covers each; the `// source:` values you kept; and the last check results.
