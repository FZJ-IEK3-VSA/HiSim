# Task: write a run's realized records in Rust

Every run writes, beside its results, the *realized record* of what it built (`realized.energy_system.yaml`: every
component's complete configuration, each value annotated with where it came from) and the parameters it was given
(`realized.simulation.yaml`). RenoVisor reads the record, and the two files together re-run the calculation. A run
without Python must write both as Python does, byte for byte (bead 4fhq.36.5).

Python writes them in `hisim/energy_system/executor.py` (`write_records`, `write_parameters`,
`SimulationParametersReader`) through `hisim/energy_system/record.py` (`RecordRealizer`, `ConfigBlockWriter`,
`SizingSourceWriter`, `realize`), `comments.py` (`AnnotatedEmitter`, `write_record`: the header line, the comment on
each `config` key, on each value a preset was overridden for or a law sized, on each sizing source), `emitter.py`,
`metadata.py` (`RunMetadata`), `audit.py` (`build_audit`: what each comment is taken from) and `parameters_format.py`
(`ParameterNormalisation`, `ParameterFileName`, `ParameterFileWriter`). Read them first, and what Rust already has:

- the record *reader*, `rust/energy_system/` (`hisim_rust_wiring.realized_record`), with `record.rs`'s
  `WrittenBlock::block` (`ConfigBlockWriter.block`: a configuration in the written form), the codec and the path
  resolver;
- **configuring** (bead 4fhq.36.2): `rust/energy_system/src/configured_system.rs`, `configure.rs` — every entry's
  configuration before sizing, its preset and its overrides;
- **sizing** (4fhq.36.3, .36.4): `rust/config/` — `resolve_sizing` gives every configuration after sizing and the
  `ResolutionReport` with its lookups (which provider each fact was read from), what the sizing comments and the
  `sizing_sources` blocks are written from.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else.

## What to produce

1. The record writer, each Python module mirrored in the Rust module of the same name and each function under its
   Python name: the realized document of an authored file (configured and sized in Rust), its comments and the text
   `write_record` writes (key order, indentation, YAML scalar spelling, the comment phrasings of `comments.py`, the
   header with the version passed in). Put a writer in the crate that mirrors its Python module's package
   (`rust/energy_system/src/` for `hisim/energy_system/`); join configuring, sizing and writing where both crates are
   visible (`rust/executor/`), since `hisim-config` depends on `hisim-wiring` and not the other way round.

2. The parameters writer: a simulation-parameters file read as `SimulationParametersReader.read` reads it (refusals as
   Python's) and written as `write_parameters` writes it (`ParameterNormalisation.normalise`, `ParameterFileWriter.text`
   with `RUN_HEADER`).

3. In `rust/simulator/python/src/lib.rs` (the engine module `hisim_rust_engine`), two pyfunctions:
   `realized_record_text(file_text: &str, path_roots_json: &str, version: &str) -> String` (the record of an authored
   file; `path_roots_json` the `${var}` roots; `version` what the header names) and `realized_parameters_text(
   parameters_text: &str) -> String`. A refusal is a `ValueError("<Python class>: <message>")`, as the module's other
   functions raise it.

Reuse what exists: the written form of a configuration is `WrittenBlock`'s, configuring and sizing are the crates'. If a
step lacks an entry point you need (for example a configured entry's preset name and override keys, or the report's
lookups by consumer), expose it from its crate in its own clearly named function and say so in your report. No
configuration class, preset or field name is written into the writer's code: it comes from the manifest and the run.

## Use the shared crates

Read `/workspace/system_docs/rust_coding_style.md` (§2 mirror the Python, §3 the shared crate, §4 the same bits).
`hisim_component::numbers::py_float_repr` spells a float as Python's `repr`; do not copy a helper a crate already has.

## Tests

Unit tests follow the style guide's §7: properties a reader can check (an overridden value carries the override
comment, a sized value names the facts it read, a record re-read by the reader gives the configurations it was written
from, a parameters file written and read back is the same run), never a text pasted from Python. Agreement with Python
is the oracle's: `/workspace/tests/rust_twins/test_realized_records.py` writes, in Python, the record of every authored
file the Rust sizing covers and the parameter record of every file in `simulation_parameters/`, and compares your texts
byte for byte.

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
HISIM_REALIZED_RECORDS_REQUIRED=1 python -m pytest -p no:cacheprovider -q -rfE tests/rust_twins/test_realized_records.py \
    -k "parameters or household_heatpump_building_sizer"
HISIM_REALIZED_RECORDS_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/rust_twins/test_realized_records.py
```

The wheels are what the tests import; rebuild and reinstall them after a Rust change. The gate also runs the
configuring, sizing, record-reader, wiring and executor harnesses. **What passes:** every case passes, none skipped; the
other harnesses still green; fmt and clippy clean; the workspace's tests green; nothing changed outside
`rust/executor/`, `rust/energy_system/src/`, `rust/config/src/`, `rust/simulator/python/src/lib.rs`,
`rust/simulator/python/Cargo.toml`, `rust/Cargo.toml` and `rust/Cargo.lock`.

## When you are done

Report: how each Python module maps to the Rust; where each comment's facts come from; anything a crate lacked and what
you exposed; the last check results.
