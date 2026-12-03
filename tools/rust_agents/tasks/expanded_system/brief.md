# Task: expand an authored file's groups and variants in Rust

An authored energy-system file can carry two switches (`roadmap/declarative_energy_systems/`, `energy_systems/README.md`):
**groups**, each with an `enabled` flag and its member components, and **variants**, each with a `selected` option and
the components every option holds. A run expands them before it does anything else: the members of a disabled group and
of every option not selected are removed, together with every `inputs` item and every `sizing_sources` reference that
named them, and the expansion record lists what was removed. RenoVisor's translator writes the house into one of the
`energy_systems/*.grouped.energy_system.yaml` twins and picks its groups and variants, so a run without Python must
expand them as Python does (bead 4fhq.36.1).

Today the Rust reader (`rust/energy_system/src/loader.rs`, `load_authored`) refuses an authored file with groups or
variants as `NotImplementedError` naming this bead, and refuses a `constructor` key in an entry. Python reads them in
`hisim/energy_system/loader.py` (`EnergySystemReader.build`: the groups and variants blocks and their refusals) and
`hisim/energy_system/model.py` (`Group`, `Variant`, `VariantOption`, `EnergySystemFile.all_components`), and expands them
in `hisim/energy_system/groups.py` (`GroupExpander`, `ExpansionRecord`, `expand_groups`). `hisim/energy_system/
executor.py` (`EnergySystemExecutor.expand`, `construct`) shows where a run expands. Read them first, and what Rust
already has: the reader (`loader.rs`, `entries.rs`, `document.rs`), the emitter (`emitter.rs`, Python's
`EnergySystemEmitter`: the format's one written style), configuring (`configure.rs`, `configured_system.rs`), sizing
(`rust/config/`) and the joins in `rust/executor/` (`authored.rs`: an authored file configured, sized and planned;
`executor.rs`: `realized_record_text`, the record writer's join).

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else.

## What to produce

1. **The reader**, in `rust/energy_system/src/loader.rs` and `entries.rs`: an authored file's `groups` and `variants`
   read into the model as `EnergySystemReader.build` reads them, with every refusal Python's (class, identifier and
   message). An entry's `constructor` key is read and kept, so the expanded file writes it back; configuring a named
   constructor stays refused as it is today (`configure.rs`). Imports and schema version 4 stay refused: they are bead
   4fhq.36.7.

2. **The expansion**, in a new `rust/energy_system/src/groups.rs` mirroring `groups.py` function by function:
   `GroupExpander`, `ExpansionRecord` with `describe`, `expand_groups`, `enabled_component_names`. The expanded file is
   what every later step reads: `authored.rs`'s configuring, sizing and planning, and the record writer.

3. **The joins**, in `rust/executor/`: `plan_of_authored`, `all_kpis_of_authored`, `hisim_main` and the record writer
   expand an authored file before configuring it, as `EnergySystemExecutor.construct` does. The record of a grouped file
   is written as `hisim/energy_system/record.py` writes it (read what it does with groups and variants).
   `realized_record_text` today assumes the authored file's path from its `name` (bead 4fhq.36.6, a guess that is wrong
   for a grouped twin, whose `name` is the plain file's): take the path as an argument instead,
   `realized_record_text(file_text, source_path, path_roots_json, version)`, and pass `hisim_main`'s argument.

4. In `rust/simulator/python/src/lib.rs` (the engine module `hisim_rust_engine`): one pyfunction
   `expanded_energy_system(file_text: &str) -> String`, answering `{"text": ..., "record": [...], "failure": null}` (the
   expanded file as the emitter writes it, the record's lines) or `{"text": null, "record": null, "failure": "<Python
   class>: <message>"}` for a document Python refuses. A document read from text has Python's origin `<text>`. Change
   `realized_record_text`'s signature as above.

Reuse what exists: the document reader, the entry reader and the emitter are the crate's; do not write a second YAML
writer or a second entry parser. No component class, preset or field name is written into the code.

## Use the shared crates

Read `/workspace/system_docs/rust_coding_style.md` (§2 mirror the Python, §3 the shared crate, §4 the same bits). Do
not copy a helper a crate already has.

## Tests

Unit tests follow the style guide's §7: properties a reader can check (a disabled group's members are gone and nothing
names them, expanding an expanded file changes nothing and records nothing, the selected option's entry of a name two
options share survives, a scalar sizing source naming a removed component is refused), never a text pasted from Python.
Agreement with Python is the oracles':

- `/workspace/tests/rust_twins/test_expanded_system.py`: every shipped authored file of schema version 3 and the three
  format mockups, every switch of each (a group flipped, all groups off, another variant option selected), and every
  document the group, variant and loader tests read, expanded or refused, compared exactly
  (`tests/rust_references/expanded_system.py` builds the corpus);
- `/workspace/tests/test_rust_pure_run.py::test_the_plan_of_an_authored_file_is_python_s`: now also the household's
  grouped twin, planned from the authored file;
- `/workspace/tests/rust_twins/test_realized_records.py`: now also the grouped twin's record, with the source path.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
for module in $(find . -name pyproject.toml -path "*python*" -not -path "./target/*" | sed 's|/pyproject.toml||'); do
    (cd "$module" && maturin build --release --out /tmp/wheels)
done
pip install --user --force-reinstall --no-deps /tmp/wheels/*.whl
# The tests build setups and need a writable cache: tests/conftest.py clears HISIM_CACHE_DIRECTORIES, so run them in
# a writable copy whose default cache is the warm cache volume.
rm -rf /tmp/ws && cp -a /workspace/. /tmp/ws/ && rm -rf /tmp/ws/hisim/inputs/cache && ln -sfn /home/agent/hisim-cache /tmp/ws/hisim/inputs/cache
cd /tmp/ws
HISIM_EXPANDED_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/rust_twins/test_expanded_system.py
HISIM_PURE_RUN_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 4 -rfE tests/test_rust_pure_run.py -k plan_of_an_authored
HISIM_REALIZED_RECORDS_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/rust_twins/test_realized_records.py
```

The wheels are what the tests import; rebuild and reinstall them after a Rust change. The gate also runs the
configuring, sizing, record-reader, wiring and executor harnesses and the whole run's `all_kpis.json`. **What passes:**
every case of the three oracles passes, none skipped; the other harnesses still green; fmt and clippy clean; the
workspace's tests green; nothing changed outside `rust/energy_system/src/`, `rust/executor/`, `rust/config/src/`,
`rust/simulator/python/src/lib.rs`, `rust/simulator/python/Cargo.toml`, `rust/Cargo.toml` and `rust/Cargo.lock`.

## When you are done

Report: how each Python function maps to the Rust; where the expansion sits in each join; anything a crate lacked and
what you exposed; the last check results.
